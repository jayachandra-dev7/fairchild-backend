from typing import Any

import httpx


class ClaudeService:
    base_url = 'https://api.anthropic.com/v1/messages'

    @classmethod
    async def generate_with_fallback(
        cls,
        *,
        api_key: str,
        model_candidates: list[str],
        prompt: str,
        max_tokens: int,
        temperature: float,
        system: str | None = None,
        response_json: bool = False,
        disable_thinking: bool = False,
        pdf_base64: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            'x-api-key': api_key,
            'anthropic-version': '2023-06-01',
            'content-type': 'application/json',
        }

        if response_json:
            # Prefill the assistant turn with an open brace so the model is forced to
            # continue a JSON object. The API returns only the continuation after '{',
            # so the leading brace is prepended back onto the extracted text below.
            messages = [
                {'role': 'user', 'content': prompt},
                {'role': 'assistant', 'content': '{'},
            ]
        elif pdf_base64:
            # A PDF is sent as a document block ahead of the instructions (Claude reads text and tables natively).
            messages = [
                {
                    'role': 'user',
                    'content': [
                        {'type': 'document', 'source': {'type': 'base64', 'media_type': 'application/pdf', 'data': pdf_base64}},
                        {'type': 'text', 'text': prompt},
                    ],
                }
            ]
        else:
            messages = [{'role': 'user', 'content': prompt}]

        last_error = ''
        async with httpx.AsyncClient(timeout=120.0) as client:
            for model in model_candidates:
                payload = {
                    'model': model,
                    'max_tokens': max_tokens,
                    'temperature': temperature,
                    'messages': messages,
                }
                if system:
                    payload['system'] = system
                if disable_thinking:
                    # Haiku 5.5 thinks by default and bills those tokens as output (about 70% of a review call's output).
                    payload['thinking'] = {'type': 'disabled'}
                response = await client.post(cls.base_url, headers=headers, json=payload)
                if response.status_code == 400 and 'thinking' in response.text and 'thinking' in payload:
                    payload.pop('thinking', None)  # a model that does not know the parameter: send without it
                    response = await client.post(cls.base_url, headers=headers, json=payload)
                if response.status_code == 400 and 'temperature' in response.text:
                    # Newer models reject the temperature parameter; retry the same model without it.
                    payload.pop('temperature', None)
                    response = await client.post(cls.base_url, headers=headers, json=payload)

                prefilled = response_json
                if response.status_code == 400 and response_json and 'thinking' not in response.text and 'temperature' not in response.text:
                    # Current-generation models reject an assistant-prefill turn. Ask for JSON in the prompt instead;
                    # callers already parse the reply tolerantly (brace scan), so no '{' is prepended in this mode.
                    prefilled = False
                    payload['messages'] = [{'role': 'user', 'content': f'{prompt}\n\nRespond with a single JSON object and nothing else.'}]
                    response = await client.post(cls.base_url, headers=headers, json=payload)

                if response.status_code < 400:
                    data = response.json()
                    text = ''.join(
                        part.get('text', '')
                        for part in data.get('content', [])
                        if part.get('type') == 'text'
                    ).strip()
                    if prefilled:
                        text = '{' + text
                    return {
                        'model': model,
                        'text': text,
                        'raw': data,
                    }

                body = response.text
                last_error = body
                if response.status_code == 404 and 'model:' in body:
                    continue
                response.raise_for_status()

        raise RuntimeError(f'No compatible Claude model found for this API key. Last error: {last_error}')

"""Google generateContent transport for the frozen expanded planner prompt."""
import http.client
import json
import os
import time
import urllib.error
import urllib.request

MODEL = 'gemini-4-argon'
URL = 'https://generativelanguage.googleapis.com/v1beta/models/' + MODEL


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def key():
    value = os.environ.get('GEMINI_API_KEY')
    if not value:
        raise ValueError('Set GEMINI_API_KEY in the Jupyter login shell.')
    return value


def exchange_json(url, headers, body=None):
    headers = {**headers, 'Accept': 'application/json'}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, headers=headers, data=data)
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=300) as response:
        return json.load(response)


def exchange(url, credential, body=None):
    return exchange_json(url, {'x-goog-api-key': credential}, body)


def metadata():
    data = exchange(URL, key())
    if data.get('name') != 'models/' + MODEL or 'generateContent' not in data.get('supportedGenerationMethods', []):
        raise ValueError('Expected Gemini model or generateContent method unavailable.')
    return {k: data.get(k) for k in ('name', 'version', 'inputTokenLimit', 'outputTokenLimit')}


def supports(metadata, limit):
    return metadata.get('name') == 'models/' + MODEL and metadata.get('outputTokenLimit', 0) >= limit


def public_prompt_and_schema(request):
    # The user message is exactly the JSON string passed to the original chat template.
    text = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    schema = json.loads(json.dumps(request['schema']))
    fields = schema['properties']['tasks']['items']['properties']
    # Keep the full schema in the prompt and validator. Google's schema subset
    # does not promise to enforce character lengths or unique array elements.
    del fields['responsibility']['minLength'], fields['responsibility']['maxLength']
    del fields['parents']['uniqueItems']
    return text, schema


def body(request, limit):
    text, schema = public_prompt_and_schema(request)
    return dict(contents=[dict(role='user', parts=[dict(text=text)])],
                generationConfig=dict(temperature=0, candidateCount=1, maxOutputTokens=limit,
                                      responseMimeType='application/json', responseJsonSchema=schema))


def extract(data):
    usage = data.get('usageMetadata') or {}
    result = dict(raw='', boundary_valid=False, outcome='no_candidate', usage=usage,
                  model_version=data.get('modelVersion'), response_id=data.get('responseId'))
    prompt, total = usage.get('promptTokenCount'), usage.get('totalTokenCount')
    if type(prompt) is int and type(total) is int and 0 <= prompt <= total:
        result.update(input_tokens=prompt, output_tokens=total-prompt)
    candidates = data.get('candidates', [])
    if len(candidates) != 1:
        result['finish'] = (data.get('promptFeedback') or {}).get('blockReason', 'no_single_candidate')
        return result
    candidate = candidates[0]
    finish = candidate.get('finishReason')
    parts = (candidate.get('content') or {}).get('parts', [])
    raw = ''.join(part.get('text', '') for part in parts if not part.get('thought'))
    result.update(raw=raw, finish=finish, outcome='response',
                  boundary_valid=finish == 'STOP' and bool(raw.strip()) and '<think>' not in raw and '</think>' not in raw)
    return result


def generate_once(send, extract_response):
    start = time.monotonic()
    try:
        response = send()
        try:
            row = extract_response(response)
        except (ValueError, TypeError, AttributeError, KeyError):
            row = dict(outcome='malformed_response', raw='', boundary_valid=False,
                       usage=response.get('usageMetadata', response.get('usage')) if isinstance(response, dict) else None)
    except urllib.error.HTTPError as exc:
        row = dict(outcome='http_error', http_status=exc.code, raw='', boundary_valid=False)
        row['retry_after'] = exc.headers.get('Retry-After') if exc.headers else None
        # Only retain the symbolic provider status; error messages can echo requests.
        try:
            error = json.loads(exc.read(16384))['error']
            status = error.get('status') or error.get('code') or error.get('type')
            if isinstance(status, str) and len(status) <= 80 and status.replace('_','').isalnum():
                row['provider_status'] = status
        except (ValueError, OSError, TypeError, KeyError, AttributeError, http.client.HTTPException):
            pass
    except (OSError, ValueError, EOFError, http.client.HTTPException) as exc:
        row = dict(outcome='delivery_unknown', error=type(exc).__name__, raw='', boundary_valid=False)
    row['seconds'] = time.monotonic()-start
    return row


def generate(payload, credential):
    return generate_once(lambda: exchange(URL + ':generateContent', credential, payload), extract)

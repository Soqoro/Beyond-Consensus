"""OpenAI Responses API planner on the expanded Experiment D public interface."""
import os

from gemini_api import exchange_json, generate_once, public_prompt_and_schema

MODEL = 'gpt-6-luna'
URL = 'https://api.openai.com/v1/responses'
MODEL_URL = 'https://api.openai.com/v1/models/' + MODEL


def key():
    credential = os.environ.get('OPENAI_API_KEY')
    if not credential:
        raise ValueError('Set OPENAI_API_KEY in the Jupyter login shell.')
    return credential


def metadata():
    obj = exchange_json(MODEL_URL, {'Authorization': 'Bearer ' + key()})
    if obj.get('id') != MODEL or obj.get('object') != 'model':
        raise ValueError('The account must return the requested model ID.')
    return {k: obj.get(k) for k in ('id', 'object', 'created', 'owned_by')}


def supports(info, _limit):
    # models.retrieve identifies the accessible model; it publishes no output ceiling.
    return info.get('id') == MODEL and info.get('object') == 'model'


def body(request, limit):
    text, schema = public_prompt_and_schema(request)
    return dict(model=MODEL, input=text, store=False, max_output_tokens=limit,
                text={'format': dict(type='json_schema', name='organisation', strict=True, schema=schema)})


def extract(data):
    usage = data.get('usage') or {}
    status = data['status']
    result = dict(raw='', boundary_valid=False, outcome='response', finish=status, usage=usage,
                  model_version=data.get('model'), response_id=data.get('id'))
    inp, out = usage.get('input_tokens'), usage.get('output_tokens')
    if (type(inp) is int and inp >= 0 and type(out) is int and out >= 0
            and usage.get('total_tokens', inp + out) == inp + out):
        result.update(input_tokens=inp, output_tokens=out)
    if status == 'failed':
        result['outcome'] = 'provider_failure'
        return result
    if status == 'incomplete':
        result['finish'] = (data.get('incomplete_details') or {}).get('reason') or status
    messages = []
    for item in data.get('output') or []:
        if item.get('type') == 'reasoning':
            continue
        if item.get('type') != 'message' or item.get('role') != 'assistant':
            return result
        messages.append(item)
    if len(messages) != 1:
        return result
    message = messages[0]
    parts = message.get('content') or []
    if any(p.get('type') == 'refusal' for p in parts):
        result['finish'] = 'refusal'
        return result
    if any(p.get('type') != 'output_text' or not isinstance(p.get('text'), str) for p in parts):
        return result
    raw = ''.join(p['text'] for p in parts)
    result.update(raw=raw, boundary_valid=(status == 'completed' and message.get('status') == 'completed'
                                          and bool(raw.strip()) and '<think>' not in raw and '</think>' not in raw))
    return result


def generate(payload, credential):
    return generate_once(lambda: exchange_json(URL, {'Authorization': 'Bearer ' + credential}, payload), extract)

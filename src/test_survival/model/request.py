"""Fields an experiment adds to the body of every model request.

`model.request` in the experiment configuration is a mapping of request-body
fields, for example the provider routing or the reasoning effort of the API. Every
generator sends them with each request: the native client, the KTester author tool
and testpilot2. The fields a generator sets itself (`MODEL_REQUEST_RESERVED` in
config.py) cannot be given there. Without the setting a request is what it always was.
"""
import json


def request_options(model):
    """The configured fields as plain JSON values; empty when none are configured."""
    return json.loads(json.dumps(model.get('request') or {}))

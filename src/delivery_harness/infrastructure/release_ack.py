"""Normalize factory acknowledgements without treating errors as success."""
def release_ack(result):
    if not isinstance(result, dict):
        raise RuntimeError('Unexpected release acknowledgement')
    if 'ok' in result:
        if result['ok'] is not True or result.get('error') is not None:
            raise RuntimeError('Sim Hours rejected release notification')
        result = result.get('data')
    if not isinstance(result, dict):
        raise RuntimeError('Unexpected release acknowledgement payload')
    return result

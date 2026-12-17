import json
import time


class ProtocolError(ValueError):
    pass


def create_message(message_type, seq, payload=None, *, ts=None, clock=time.time):
    if not isinstance(message_type, str) or not message_type:
        raise ProtocolError('消息 type 无效')
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ProtocolError('消息 seq 无效')
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ProtocolError('消息 payload 必须是对象')
    if ts is None:
        ts = clock()
    message = {'type': message_type, 'seq': seq, 'ts': ts, 'payload': payload}
    validate_message(message)
    return message


def validate_message(message):
    if not isinstance(message, dict):
        raise ProtocolError('消息必须是对象')
    if set(message) != {'type', 'seq', 'ts', 'payload'}:
        raise ProtocolError('消息必须仅包含 type/seq/ts/payload')
    if not isinstance(message['type'], str) or not message['type']:
        raise ProtocolError('消息 type 无效')
    if isinstance(message['seq'], bool) or not isinstance(message['seq'], int) or message['seq'] < 1:
        raise ProtocolError('消息 seq 无效')
    if isinstance(message['ts'], bool) or not isinstance(message['ts'], (int, float)):
        raise ProtocolError('消息 ts 无效')
    if not isinstance(message['payload'], dict):
        raise ProtocolError('消息 payload 必须是对象')
    return message


def encode_message(message):
    validate_message(message)
    return json.dumps(message, ensure_ascii=False, separators=(',', ':'))


def decode_message(raw):
    if isinstance(raw, dict):
        return validate_message(raw)
    try:
        message = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ProtocolError('消息不是有效 JSON') from exc
    return validate_message(message)


class MessageFactory:
    def __init__(self, *, clock=time.time, initial_seq=0):
        self.clock = clock
        self._seq = initial_seq

    def create(self, message_type, payload=None):
        self._seq += 1
        return create_message(message_type, self._seq, payload, clock=self.clock)

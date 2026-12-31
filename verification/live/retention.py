"""Verify post-expiry behavior using the test network's real consumer queues."""
from base64 import b64encode
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

from probe import broker, ready
from reservation import ITEM, REQUESTS, RESERVES, fetch, http, login, outcome, payload_for, register, rejected_detail

ORDERS = 'reserve-request.topic.reserved'
RESULTS = 'inventory-updated.topic.reserved'


def acknowledged(expected):
    queues = {q['name']: q for q in broker('queues') if q['name'] in (ORDERS, RESULTS)}
    return len(queues) == 2 and all(q.get('message_stats', {}).get('ack') == expected
                                    and q.get('messages') == 0 for q in queues.values())


def replay(reservation):
    body = json.dumps({'reserveId': reservation, 'reserveItemId': 105, 'reserveQty': 2})
    message = {'properties': {'content_type': 'application/json', 'delivery_mode': 2},
               'routing_key': ORDERS, 'payload': body, 'payload_encoding': 'string'}
    auth = b64encode(('bus:' + os.environ['BUS_PASSWORD']).encode()).decode()
    request = Request('http://rabbitmq:15672/api/exchanges/%2F/amq.default/publish',
                      data=json.dumps(message).encode(),
                      headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/json'})
    with urlopen(request, timeout=10) as response:
        assert json.load(response)['routed']


def check():
    account = register()
    bearer, owner = login(account)
    url = ITEM.rsplit('/', 1)[0] + '/105'
    item = fetch(url, bearer=bearer)
    assert item['inventoryQty'] == 3
    ids = []
    for accepted in (True, False):
        order = fetch(REQUESTS, bearer=bearer, payload=payload_for(item, 2), status=201)
        reservation = str(UUID(order['reserveId']))
        assert outcome(reservation, bearer) is accepted
        ids.append(reservation)
    assert [outcome(key, bearer) for key in ids] == [True, False]
    assert fetch(url, bearer=bearer)['inventoryQty'] == 1
    ready('initial acknowledgements', lambda: acknowledged(2))
    print(json.dumps(ids), flush=True)
    if input() != 'restored':
        raise RuntimeError('Expected restored MySQL and restarted services')
    bearer, restored_owner = login(account)
    assert restored_owner == owner
    events = [outcome(key, bearer) for key in ids]
    assert events == [True, False]
    detail = fetch(RESERVES + ids[0], bearer=bearer)
    assert detail['userId'] == owner and detail['reserveStatusId'] == 'approve'
    assert detail['reserveItem']['inventoryQty'] == 1
    rejected_detail(ids[1], bearer)
    print(json.dumps({'events': events, 'remaining': detail['reserveItem']['inventoryQty']}), flush=True)
    if input() != 'pruned':
        raise RuntimeError('Expected completed maintenance')
    for key in ids:
        replay(key)

    ready('late order and decision acknowledgements', lambda: acknowledged(4), 45)
    for key in ids:
        try:
            with http(REQUESTS + '/direct/' + key, bearer=bearer, stream=True):
                raise AssertionError('Expired stream was recreated')
        except HTTPError as error:
            with error:
                assert error.code == 400, f'Expired stream status: {error.code}'
    detail = fetch(RESERVES + ids[0], bearer=bearer)
    assert detail['userId'] == owner and detail['reserveStatusId'] == 'approve'
    assert detail['reserveItem']['inventoryQty'] == 3
    rejected_detail(ids[1], bearer)
    print(json.dumps({'lateDeliveries': len(ids), 'remaining': detail['reserveItem']['inventoryQty']}))


if __name__ == '__main__':
    check()

"""Exercise the public reservation flow against the gateway, not the event producers."""
import json
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

from probe import GATEWAY

ITEM = '/reserve-item-service/api/v1/reserve-items/101'
REQUESTS = '/reserve-request-service/api/v1/requests'
RESERVES = '/reserve-check-service/api/v1/reserves/'


def http(path, *, payload=None, bearer=None, status=200, stream=False):
    media = 'text/event-stream' if stream else 'application/json'
    headers = {'Accept': media}
    if bearer:
        headers['Authorization'] = 'Bearer ' + bearer
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload, ensure_ascii=False).encode()
    req = Request(GATEWAY + path, data=data, headers=headers)
    print(req.get_method(), path.split('/api/')[0], 'SSE' if stream else '', file=sys.stderr)
    response = urlopen(req, timeout=35 if stream else 30)
    if response.status != status or response.url != req.full_url:
        response.close()
        raise AssertionError(f'Unexpected HTTP {response.status} for {req.get_method()} {path}')
    return response


def fetch(path, **kwargs):
    with http(path, **kwargs) as response:
        assert response.headers.get_content_type() == 'application/json', path
        return json.load(response)


def register():
    account = {'email': f'{secrets.token_hex(6)}@example.invalid', 'password': 'Q7!' + secrets.token_hex(7)}
    assert fetch('/user-service/api/v1/users/join', payload={**account, 'userName': '예약검증'}, status=201) is True
    return account


def login(account=None):
    if account is None:
        account = register()
    with http('/user-service/login', payload=account) as response:
        bearer = response.headers['access-token']
        owner = response.headers['token-id']
        assert bearer and owner, 'Missing login response headers'
        return bearer, owner


def outcome(reservation, bearer):
    # Unlike the portal, also observe the server closing the response after the result.
    with http(REQUESTS + '/direct/' + reservation, bearer=bearer, stream=True) as response:
        assert response.headers.get_content_type() == 'text/event-stream'
        deadline = time.monotonic() + 35
        data = []
        result = None
        for raw in response:
            if time.monotonic() >= deadline:
                raise TimeoutError('SSE delivered only heartbeats')
            line = raw.decode('utf-8').rstrip('\r\n')
            if line.startswith('data:'):
                data.append(line[5:].removeprefix(' '))
            elif not line and data:
                message = '\n'.join(data)
                data.clear()
                assert result is None, 'Event after final reservation result'
                if message == 'no news is good news':
                    continue
                assert message in ('true', 'false'), 'Unexpected reservation SSE payload'
                result = message == 'true'
        assert result is not None and not data, 'SSE closed without a complete result'
        return result


def payload_for(item, quantity):
    payload = {key: item[key] for key in ('reserveItemId', 'locationId', 'categoryId', 'totalQty', 'reserveMethodId',
                                         'reserveMeansId', 'operationStartDate', 'operationEndDate',
                                         'requestStartDate', 'requestEndDate')}
    payload.update(reserveQty=quantity, reservePurposeContent='교육 신청', userContactNo='010-0000-0000',
                   userEmail='student@example.invalid')
    return payload


def check():
    bearer, owner = login()
    item = fetch(ITEM, bearer=bearer)
    assert (item['reserveItemId'], item['categoryId'], item['totalQty'], item['inventoryQty']) == (101, 'education', 3, 3)
    assert item['reserveMeansId'] == 'realtime' and item['selectionMeansId'] == 'fcfs'
    payload = payload_for(item, 2)
    ids, events = [], []
    for expected in (True, False):
        created = fetch(REQUESTS, bearer=bearer, payload=payload, status=201)
        reservation = str(UUID(created['reserveId']))
        assert reservation not in ids and created['userId'] == owner
        assert created['reserveItemId'] == 101 and created['reserveQty'] == 2
        assert created['reservePurposeContent'] == payload['reservePurposeContent']
        ids.append(reservation)
        result = outcome(reservation, bearer)
        events.append(result)
        print('Reservation 201, SSE:', result, file=sys.stderr)
        assert result is expected, 'SSE result differs from available inventory'
        after = fetch(ITEM, bearer=bearer)
        assert (after['totalQty'], after['inventoryQty']) == (3, 1), 'Incorrect remaining stock'
    detail = fetch(RESERVES + ids[0], bearer=bearer)
    assert (detail['reserveId'], detail['userId'], detail['reserveQty']) == (ids[0], owner, 2)
    assert detail['reserveStatusId'] == 'approve' and detail['reserveItemId'] == 101
    assert detail['reserveItem']['reserveItemId'] == 101 and detail['reserveItem']['inventoryQty'] == 1
    assert detail['userName'] == '예약검증'
    rejected_detail(ids[1], bearer)
    # A completed stream can be opened again even for a rejected (deleted) reservation.
    assert [outcome(reservation, bearer) for reservation in ids] == events
    return {'ids': ids, 'initialStock': item['inventoryQty'], 'events': events}


def rejected_detail(reservation, bearer):
    try:
        fetch(RESERVES + reservation, bearer=bearer)
    except HTTPError as error:
        with error:
            if error.code != 400:
                raise
            rejected = json.load(error)
            assert rejected['code'] == 'E003' and rejected['status'] == 400
    else:
        raise AssertionError('The rejected reservation is still visible')


if __name__ == '__main__':
    print(json.dumps(check()))

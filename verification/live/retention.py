"""Observe booking outcomes across storage loss and expiry using the original customer's account."""
import json
from urllib.error import HTTPError
from uuid import UUID

from attachments import API, FILES, upload, verify_files
from broker_recovery import acknowledged, replay
from probe import ready
from reservation import ITEM, REQUESTS, RESERVES, fetch, http, login, outcome, payload_for, register, rejected_detail


def submit_pending(bearer):
    # Keep these IDs only for verifying the response. Recovery reads its inputs from MySQL.
    orders = []
    for item_id, quantity in [(106, 2), (106, 4), (107, 1)]:
        item = fetch(ITEM.rsplit('/', 1)[0] + '/' + str(item_id), bearer=bearer)
        order = fetch(REQUESTS, bearer=bearer, payload=payload_for(item, quantity), status=201)
        orders.append(str(UUID(order['reserveId'])))
    return orders


def check():
    account = register()
    bearer, owner = login(account)
    url = ITEM.rsplit('/', 1)[0] + '/105'
    item = fetch(url, bearer=bearer)
    assert item['inventoryQty'] == 3
    code = upload(bearer, FILES)
    ids = []
    for accepted in (True, False):
        payload = payload_for(item, 2)
        if accepted:
            payload['attachmentCode'] = code
        order = fetch(REQUESTS, bearer=bearer, payload=payload, status=201)
        reservation = str(UUID(order['reserveId']))
        assert outcome(reservation, bearer) is accepted
        ids.append(reservation)
    assert [outcome(key, bearer) for key in ids] == [True, False]
    assert fetch(url, bearer=bearer)['inventoryQty'] == 1
    original = verify_files(bearer, ids[0], code, 0)
    ready('initial acknowledgements', lambda: acknowledged(2))
    print(json.dumps(ids), flush=True)
    if input() != 'submit':
        raise RuntimeError('Expected inventory locks')
    stranded = submit_pending(bearer)
    print('submitted', flush=True)
    if input() != 'after-cutoff':
        raise RuntimeError('Expected a selected recovery point')
    later = upload(bearer, [('later.txt', 'text/plain', b'not part of the snapshot')])
    assert later != code and len(fetch(API + 'attachments/' + later, bearer=bearer)) == 1
    print('uploaded', flush=True)
    if input() != 'restored':
        raise RuntimeError('Expected restored MySQL and restarted services')
    bearer, restored_owner = login(account)
    assert restored_owner == owner
    events = [outcome(key, bearer) for key in ids]
    assert events == [True, False]
    detail = fetch(RESERVES + ids[0], bearer=bearer)
    assert detail['userId'] == owner and detail['reserveStatusId'] == 'approve'
    assert detail['reserveItem']['inventoryQty'] == 1
    assert detail['attachmentCode'] == code
    assert verify_files(bearer, ids[0], code, 1) == original
    assert fetch(API + 'attachments/' + later, bearer=bearer) == []
    rejected_detail(ids[1], bearer)
    resumed = [outcome(key, bearer) for key in stranded]
    assert resumed == [True, False, True]
    rejected_detail(stranded[1], bearer)
    for key, item_id, left in [(stranded[0], 106, 3), (stranded[2], 107, 1)]:
        restored = fetch(RESERVES + key, bearer=bearer)
        assert restored['userId'] == owner and restored['reserveStatusId'] == 'approve'
        assert restored['reserveItemId'] == item_id and restored['reserveItem']['inventoryQty'] == left
    print(json.dumps({'events': events, 'remaining': detail['reserveItem']['inventoryQty'],
                      'resumed': resumed, 'downloads': len(original)}), flush=True)
    if input() != 'pruned':
        raise RuntimeError('Expected completed maintenance')
    for key in ids:
        replay({'reserveId': key, 'reserveItemId': 105, 'reserveQty': 2})

    ready('late order and decision acknowledgements', lambda: acknowledged(len(stranded) + len(ids)), 45)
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

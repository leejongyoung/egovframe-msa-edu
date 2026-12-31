"""Rebuild the isolated booking queues from committed application state, not a broker export."""
from base64 import b64encode
import json
import os
import sys
from urllib.request import Request, urlopen
from uuid import UUID

from probe import broker, ready

ORDERS = 'reserve-request.topic.reserved'
RESULTS = 'inventory-updated.topic.reserved'
NOTIFICATIONS = 'success-or-not.direct'


def pending(sql):
    # Only real-time, first-come education bookings use this worker. Never approve review requests.
    rows = sql('''SELECT r.reserve_id, r.reserve_item_id, r.reserve_qty,
                         d.reserve_item_id, d.reserve_qty, d.accepted
                  FROM reservation.reserve r JOIN reserve_item i USING (reserve_item_id)
                  LEFT JOIN reserve_inventory_result d ON d.reserve_id=r.reserve_id
                  LEFT JOIN reservation.reserve_stream_result s ON s.reserve_id=r.reserve_id
                  WHERE r.reserve_status_id='request' AND r.category_id='education'
                    AND i.reserve_means_id='realtime' AND i.selection_means_id='fcfs'
                    AND s.reserve_id IS NULL ORDER BY r.create_date, r.reserve_id;''')
    orders = []
    decisions = []
    for row in rows.splitlines():
        key, item, qty, prior_item, prior_qty, accepted = row.split('\t')
        if prior_item != 'NULL':
            if (item, qty) != (prior_item, prior_qty):
                raise ValueError('Restored booking conflicts with its inventory decision')
            decisions.append(int(accepted))
        orders.append({'reserveId': str(UUID(key)), 'reserveItemId': int(item), 'reserveQty': int(qty)})
    return orders, decisions


def acknowledged(expected):
    queues = {q['name']: q for q in broker('queues') if q['name'] in (ORDERS, RESULTS)}
    return len(queues) == 2 and all(q.get('message_stats', {}).get('ack', 0) == expected
                                    and q.get('messages') == 0 for q in queues.values())


def send(method, path, payload):
    auth = b64encode(('bus:' + os.environ['BUS_PASSWORD']).encode()).decode()
    request = Request('http://rabbitmq:15672/api/' + path, method=method, data=json.dumps(payload).encode(),
                      headers={'Authorization': 'Basic ' + auth, 'Content-Type': 'application/json'})
    with urlopen(request, timeout=10) as response:
        if path.endswith('/publish') and not json.load(response)['routed']:
            raise RuntimeError('No route to the restored inventory worker')


def replay(order):
    send('POST', 'exchanges/%2F/reserve-request.topic/publish', {
        'properties': {'content_type': 'application/json', 'delivery_mode': 2},
        'routing_key': 'reserve-request.topic', 'payload': json.dumps(order), 'payload_encoding': 'string'})


def reconcile(orders):
    # Spring rebinds both consumer groups, but per-reservation bindings only exist after a POST.
    ready('empty consumer queues', lambda: acknowledged(0))
    send('PUT', 'exchanges/%2F/' + NOTIFICATIONS, {'type': 'direct', 'durable': True, 'auto_delete': False})
    for order in orders:
        key = str(UUID(order['reserveId']))
        send('PUT', 'queues/%2F/' + key, {'durable': True, 'auto_delete': False, 'arguments': {'x-expires': 1800000}})
        send('POST', f'bindings/%2F/e/{NOTIFICATIONS}/q/{key}', {'routing_key': key, 'arguments': {}})
    for order in orders:
        # Reuse the real inventory consumer: it re-emits committed approvals and refusals.
        replay(order)
    ready('restored order and result acknowledgements', lambda: acknowledged(len(orders)))
    keys = {order['reserveId'] for order in orders}
    ready('restored result notifications', lambda: keys == {
        q['name'] for q in broker('queues') if q['name'] in keys and q.get('messages_ready') == 1})


if __name__ == '__main__':
    reconcile(json.load(sys.stdin))

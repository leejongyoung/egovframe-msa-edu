"""Read-only HTTP checks executed inside the isolated integration network."""
from base64 import b64encode
from hashlib import sha256
import json
import os
import socket
import sys
import time
from urllib.request import Request, urlopen

ROUTES = {
    'board-service': ('/api/v1/boards/{boardNo}', 'get', '200'),
    'portal-service': ('/api/v1/contents/{contentNo}', 'get', '200'),
    'user-service': ('/api/v1/authorizations/check', 'get', '200'),
    'reserve-check-service': ('/api/v1/reserves', 'get', '200'),
    'reserve-item-service': ('/api/v1/reserve-items', 'get', '200'),
    'reserve-request-service': ('/api/v1/requests', 'post', '201'),
}
GATEWAY = 'http://apigateway:8000'
DISCOVERY = 'http://discovery:8761/eureka/apps'


def request(url, login=None, plain=False, timeout=8):
    headers = {'Accept': '*/*' if plain else 'application/json'}
    if login:
        user, pwd = login
        headers['Authorization'] = 'Basic ' + b64encode(f'{user}:{os.environ[pwd]}'.encode()).decode()
    with urlopen(Request(url, headers=headers), timeout=timeout) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError(f'unexpected response to {url}: {response.status}')
        if plain:
            return response.read().decode()
        if 'json' not in response.headers.get_content_type():
            raise ValueError(f'expected JSON at {url}')
        return json.load(response)


def ready(label, check, seconds=120):
    deadline = time.monotonic() + seconds
    while True:
        try:
            value = check()
            if value:
                return value
            reason = 'not ready'
        except (OSError, ValueError) as exc:
            reason = str(exc)
        if time.monotonic() >= deadline:
            raise TimeoutError(f'{label}: {reason}')
        time.sleep(2)


def registry():
    apps = request(DISCOVERY, ('registry', 'EUREKA_PASSWORD'))['applications']['application']
    ports = {}
    for app in apps:
        instances = app['instance']
        if len(instances) != 1 or instances[0]['status'] != 'UP':
            return None
        ports[app['name'].lower()] = int(instances[0]['port']['$'])
    return ports


def healthy(base):
    return request(base + '/actuator/health')['status'] == 'UP'


def broker(path):
    return request('http://rabbitmq:15672/api/' + path, ('bus', 'BUS_PASSWORD'))


def routed_to(name, port):
    via = GATEWAY + '/' + name
    if not healthy(via):
        return False
    info = request(via + '/actuator/health-info', plain=True)
    return ('GET ' + name.replace('-', ' ').title() + ' on' in info
            and 'local.server.port :' + str(port) in info
            and 'egov.message :' + os.environ['MARKER'] in info)


def check_all():
    names = set(ROUTES) | {'apigateway'}
    def registered():
        found = registry()
        if found and set(found) == names:
            return found
        raise ValueError('registered: ' + ', '.join(sorted(found or {})))

    ports = ready('seven Eureka clients', registered, 240)
    assert ports['apigateway'] == 8000
    checks = {}
    for name, (path, verb, status) in ROUTES.items():
        direct = f'http://{name}:{ports[name]}'
        via = GATEWAY + '/' + name
        print('Checking', name, file=sys.stderr)
        ready(name + ' health', lambda: healthy(direct), 45)
        ready(name + ' via gateway', lambda: routed_to(name, ports[name]))
        # The first request builds the OpenAPI model before returning any bytes.
        doc = request(via + '/v3/api-docs', timeout=30)
        local = request(direct + '/v3/api-docs')
        assert doc['openapi'].startswith('3.') and doc['paths'] == local['paths'], name
        assert doc.get('components') == local.get('components'), name
        assert status in doc['paths'][path][verb]['responses'], name
        operations = sorted(f'{method} {route}' for route, methods in doc['paths'].items()
                            for method in methods if method in ('get', 'post', 'delete', 'put', 'patch', 'head', 'options', 'trace'))
        checks[name] = {'paths': len(doc['paths']), 'operations': len(operations),
                        'sha256': sha256('\n'.join(operations).encode()).hexdigest()}
    for name, path, field, title in [('board-service', 'boards', 'board', '공지사항'),
                                    ('portal-service', 'contents', 'content', '소개')]:
        url = f'/{name}/api/v1/{path}/1'
        print('Reading', url, file=sys.stderr)
        result = request(GATEWAY + url, timeout=30)
        assert result[field + 'No'] == 1 and result[field + 'Name'] == title, name
    swagger = request(GATEWAY + '/v3/api-docs/swagger-config')
    assert sorted(u['url'] for u in swagger['urls']) == sorted('/' + n + '/v3/api-docs' for n in ROUTES)
    assert healthy('http://config:8888') and healthy(GATEWAY)
    assert registry() == ports
    queues = ready('active AMQP consumers', active_queues)
    print(json.dumps({'boot': os.environ['BOOT'], 'jdk': os.environ['JDK'], 'clients': sorted(ports),
                      'services': checks, 'broker': queues, 'fixtureReads': ['board', 'content']}, sort_keys=True))


def active_queues():
    names = {q['name'] for q in broker('queues') if q['consumers'] > 0}
    topics = ['reserve-request.topic', 'inventory-updated.topic']
    if all(any(name.startswith(topic + '.') for name in names) for topic in topics):
        return topics


def event_state(stage):
    queues = {q['name']: q for q in broker('queues')}
    orders = queues.get('reserve-request.topic.reserved')
    results = queues.get('inventory-updated.topic.reserved')
    if not orders or not results:
        return False

    def matches(queue, consumers, waiting, processing):
        return (queue['durable'] and queue.get('consumers') == consumers
                and queue.get('messages_ready') == waiting and queue.get('messages_unacknowledged') == processing)

    if stage == 'queued':
        return orders.get('messages') == 3 and orders.get('messages_unacknowledged', 0) >= 1
    if stage == 'split':
        return matches(orders, 1, 0, 1) and matches(results, 0, 2, 0)
    if stage == 'stranded':
        if matches(orders, 0, 1, 0) and matches(results, 0, 2, 0):
            return {'lostRequests': orders['messages_ready'], 'lostResults': results['messages_ready']}
        return False
    if stage == 'contending':
        return orders.get('consumers') == 2 and orders.get('messages_unacknowledged', 0) >= 2
    if stage == 'in-flight':
        return matches(orders, 1, 0, 1)
    if stage == 'requeued':
        return matches(orders, 0, 1, 0)
    if stage == 'offline':
        return matches(orders, 0, 2, 0) and matches(results, 0, 0, 0)
    if stage == 'redelivered':
        return (matches(orders, 1, 0, 0) and matches(results, 0, 1, 0)
                and orders.get('message_stats', {}).get('redeliver', 0) >= 1)
    if stage == 'outcomes':
        return matches(orders, 1, 0, 0) and matches(results, 0, 2, 0)
    if stage == 'rejoined':
        return (matches(orders, 1, 0, 0) and matches(results, 1, 0, 0)
                and routed_to('reserve-item-service', 8090) and routed_to('reserve-request-service', 8091))
    if stage == 'replicas':
        if not matches(orders, 2, 0, 0) or not matches(results, 1, 0, 0):
            return False
        # A second broker consumer does not imply that both HTTP instances are ready.
        apps = request(DISCOVERY, ('registry', 'EUREKA_PASSWORD'))['applications']['application']
        workers = next((app['instance'] for app in apps if app['name'].lower() == 'reserve-item-service'), [])
        return (len(workers) == 2 and all(worker['status'] == 'UP' for worker in workers)
                and healthy('http://reserve-item-service:8090') and healthy('http://reserve-item-peer:8090')
                and routed_to('reserve-item-service', 8090))
    raise ValueError(stage)


if __name__ == '__main__':
    stage = sys.argv[1]
    if stage == 'infra':
        def database():
            with socket.create_connection(('mysql', 3306), 3) as conn:
                return bool(conn.recv(8))
        ready('MySQL', database)
        ready('RabbitMQ', lambda: broker('overview')['rabbitmq_version'])
        ready('Zipkin', lambda: request('http://zipkin:9411/health')['status'] == 'UP')
    elif stage == 'blank':
        ready('replacement RabbitMQ', lambda: broker('overview')['rabbitmq_version'])
        assert not broker('queues'), 'Replacement broker retained old queues'
        assert not any(e['name'] and not e['name'].startswith('amq.') for e in broker('exchanges'))
    elif stage == 'config':
        ready('config', lambda: healthy('http://config:8888'))
        source = request('http://config:8888/board-service/default')['propertySources']
        assert any(p['source'].get('egov.message') == os.environ['MARKER'] for p in source)
    elif stage == 'discovery':
        ready('discovery', lambda: registry() == {})
    elif stage == 'apigateway':
        ready('apigateway', lambda: healthy(GATEWAY))
    elif stage == 'all':
        check_all()
    elif stage == 'disposed':
        booked = set(json.loads(os.environ['BOOKED']))
        ready('SSE queue disposal', lambda: not booked.intersection(q['name'] for q in broker('queues')), 35)
    else:
        # Do not warm up the catalogue before the first real detail request.
        result = ready(stage, lambda: event_state(stage),
                       120 if stage in ('rejoined', 'replicas', 'outcomes', 'redelivered') else 30)
        if stage == 'stranded':
            print(json.dumps(result))

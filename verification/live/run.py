"""Run all nine applications without publishing host ports or using shared volumes."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
from select import select
import subprocess as sp
import tempfile
from uuid import UUID
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

from attachment_store import AttachmentStore, MOUNT
from broker_recovery import pending as pending_bookings
from database import FixtureDatabase, data_volume, volume_present
from probe import ROUTES, ready
from results_db import prune, upgrade

ROOT = Path(__file__).resolve().parents[2]
APPS = ['config', 'discovery', 'apigateway', *ROUTES]
DB, BUS, TRACE, PY = 'mysql:8.4', 'rabbitmq:3.13-management', 'openzipkin/zipkin:3.4', 'python:3.13-alpine'
MAIL = 'axllent/mailpit:v1.27.10'


def package(name, boot):
    app = ROOT / 'backend' / name
    sp.run(['./gradlew', '--max-workers=2', '--console=plain', '-PbootVersion=' + boot, 'bootJar'],
           cwd=app, check=True)
    jar = app / 'build/libs' / (name + '.jar')
    with ZipFile(jar) as z:
        if f'BOOT-INF/lib/spring-boot-{boot}.jar' not in z.namelist():
            raise ValueError(f'{name}: unexpected Boot version')
        classes = [p for p in z.namelist() if p.startswith('BOOT-INF/classes/') and p.endswith('.class')]
        if not classes or any(z.open(p).read(8)[6:] != b'\x00=' for p in classes):
            raise ValueError(f'{name}: expected Java 17 bytecode')
    return jar


def docker(*args, **kwargs):
    return sp.run(['docker', *args], text=True, check=True, **kwargs)


def start_mail(start, folder):
    # The user service verifies the local SMTP certificate without contacting an external provider.
    cert, key, auth = folder / 'mail.crt', folder / 'mail.key', folder / 'auth'
    password = secrets.token_hex(20)
    auth.write_text('consumer:' + password + '\n')
    sp.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=mailpit',
            '-addext', 'subjectAltName=DNS:mailpit', '-keyout', key, '-out', cert], check=True, stderr=sp.PIPE)
    sp.run(['keytool', '-importcert', '-noprompt', '-alias', 'mailpit', '-file', cert, '-keystore', folder / 'trust.p12',
            '-storepass', 'changeit', '-storetype', 'PKCS12'], check=True)
    start('mailpit', MAIL, {}, '--user', '0:0', '-v', f'{folder}:/mail:ro',
          command=['--smtp-tls-cert', '/mail/mail.crt', '--smtp-tls-key', '/mail/mail.key',
                   '--smtp-require-starttls', '--smtp-auth-file', '/mail/auth'])
    return password


def main(boot, jdk, folder):
    version = sp.check_output(['java', '-version'], stderr=sp.STDOUT, text=True)
    if f'version "{jdk}.' not in version:
        raise ValueError('Select the matching build JDK first')
    jvm = f'eclipse-temurin:{jdk}-jdk'
    for image in (DB, BUS, TRACE, MAIL, PY, jvm):
        if sp.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
            docker('pull', image)
    runtime = docker('run', '--rm', '--network', 'none', jvm, 'java', '--version', stdout=sp.PIPE).stdout
    if not runtime.startswith('openjdk ' + jdk + '.'):
        raise ValueError('Unexpected JVM: ' + runtime)
    print('Build:', version.splitlines()[0], 'runtime:', runtime.splitlines()[0], flush=True)
    jars = {name: package(name, boot) for name in APPS}
    network = 'msa-files4-' + secrets.token_hex(7)
    attachments = AttachmentStore(folder)
    containers = []
    credentials = {k: secrets.token_hex(20) for k in ['DB_PASSWORD', 'EUREKA_PASSWORD', 'BUS_PASSWORD']}
    marker = 'live-' + secrets.token_hex(6)
    common = {'TZ': 'Asia/Seoul', 'SPRING_PROFILES_ACTIVE': 'default', 'APP_HOME': '/app',
              'SPRING_CLOUD_CONFIG_URI': 'http://config:8888', 'EUREKA_INSTANCE_HOSTNAME': 'discovery',
              'MYSQL_HOSTNAME': 'mysql', 'ZIPKIN_HOSTNAME': 'zipkin', 'RABBITMQ_HOSTNAME': 'rabbitmq',
              'APIGATEWAY_HOSTNAME': 'apigateway', 'DB_USERNAME': 'msaportal',
              'DB_PASSWORD': credentials['DB_PASSWORD'], 'EUREKA_USERNAME': 'registry',
              'EUREKA_PASSWORD': credentials['EUREKA_PASSWORD'],
              'SPRING_RABBITMQ_USERNAME': 'bus', 'SPRING_RABBITMQ_PASSWORD': credentials['BUS_PASSWORD'],
              'EUREKA_CLIENT_REGISTRYFETCHINTERVALSECONDS': '4',
              'SPRING_CLOUD_LOADBALANCER_CACHE_TTL': '4s',
              'EUREKA_INSTANCE_LEASERENEWALINTERVALINSECONDS': '5'}

    def start(name, image, env, *options, command=()):
        container = network + '-' + name
        args = ['create'] if name == 'portal-service' else ['run', '-d']
        args.extend(['--name', container, '--network', network, '--network-alias', name])
        for key in env:
            args.extend(['-e', key])
        created = docker(*args, *options, image, *command, env={**os.environ, **env}, stdout=sp.PIPE)
        containers.append(container)
        if name == 'portal-service':
            # Populate the new mount before the portal can serve any file requests.
            attachments.mount(created.stdout.strip(), sql)
            docker('start', container, stdout=sp.DEVNULL)
        return created.stdout.strip()

    def start_broker():
        return start('rabbitmq', BUS, {'RABBITMQ_DEFAULT_USER': 'bus',
                                       'RABBITMQ_DEFAULT_PASS': credentials['BUS_PASSWORD'],
                                       'RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS': '+S 2:2'})

    def launch(name, replica=None):
        env = dict(common)
        instance = replica or name
        args = []
        if name in ('reserve-item-service', 'reserve-request-service'):
            # The config server builds instance-id from spring.application.instance_id
            # and uses eureka.instance.hostname for the registry itself, not a worker.
            port = 8090 if name == 'reserve-item-service' else 8091
            args = [f'--server.port={port}', f'--spring.application.instance_id={instance}']
        options = ['-w', '/app', '-v', f'{jars[name]}:/app/service.jar:ro']
        if instance == 'reserve-item-service':
            # Only this worker can reach its debugger. No debug port is published.
            env['JAVA_TOOL_OPTIONS'] = '-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,address=127.0.0.1:5005'
            options += ['-v', f'{ROOT}/verification/live/HoldPublish.java:/app/HoldPublish.java:ro']
        elif name == 'config':
            env['SPRING_PROFILES_ACTIVE'] = 'native,default'
            options += ['-v', f'{ROOT}/config:/data/config:ro']
            overrides = {'egov.message': marker, 'spring.rabbitmq.username': 'bus',
                         'spring.rabbitmq.password': credentials['BUS_PASSWORD'],
                         'spring.mail.host': 'mailpit', 'spring.mail.port': '1025',
                         'spring.mail.username': 'consumer', 'spring.mail.password': mail_password,
                         'token.secret': secrets.token_hex(48)}
            env['SPRING_APPLICATION_JSON'] = json.dumps({'spring.cloud.config.server': {
                'native': {'search-locations': 'file:/data/config/'}, 'overrides': overrides}})
        elif name == 'discovery':
            env.update(SPRING_SECURITY_USER_NAME='registry', SPRING_SECURITY_USER_PASSWORD=credentials['EUREKA_PASSWORD'],
                       EUREKA_SERVER_USEREADONLYRESPONSECACHE='false')
        elif name == 'portal-service':
            options += ['-v', MOUNT]
            args.append('--file.directory=' + MOUNT)
        elif name == 'reserve-check-service' and os.getenv('LOCAL_DIAGNOSTICS'):
            args.append('--logging.level.io.github.resilience4j.circuitbreaker.internal.CircuitBreakerStateMachine=DEBUG')
        elif name == 'user-service':
            options += ['-v', f'{folder}/trust.p12:/app/trust.p12:ro']
            env['JAVA_TOOL_OPTIONS'] = '-Djavax.net.ssl.trustStore=/app/trust.p12 -Djavax.net.ssl.trustStorePassword=changeit'
        start(instance, jvm, env, *options, command=['java', '-XX:ActiveProcessorCount=2', '-XX:TieredStopAtLevel=1', '-Xms64m', '-Xmx440m',
                                                    '-Xss512k', '-jar', 'service.jar', *args])

    database = FixtureDatabase(DB, network, credentials['DB_PASSWORD'])
    mysql = ['exec', '-i', network + '-mysql', 'sh', '-ec',
             'MYSQL_PWD="$MYSQL_PASSWORD" exec mysql -h127.0.0.1 -u"$MYSQL_USER" --default-character-set=utf8mb4 -BN --unbuffered msaportal']

    def sql(statement):
        return docker(*mysql, input=statement, stdout=sp.PIPE).stdout.strip()

    @contextmanager
    def hold_stock(item):
        # Hold the row without changing it. EOF releases the lock even if a checkpoint fails.
        with sp.Popen(['docker', *mysql], stdin=sp.PIPE, stdout=sp.PIPE, text=True) as session:
            session.stdin.write(f'START TRANSACTION; SELECT 1 FROM reserve_item WHERE reserve_item_id={item} FOR UPDATE;\n')
            session.stdin.flush()
            if not select([session.stdout], [], [], 15)[0] or session.stdout.readline().strip() != '1':
                raise RuntimeError('Failed to acquire inventory test lock')
            yield
        if session.returncode:
            raise RuntimeError('Inventory test lock session failed')

    def seed():
        # Only seed the catalogue. Registration, login and reservation go through the gateway.
        sql("""
            INSERT INTO location(location_id, location_name) VALUES (101, '교육장');
            INSERT INTO reserve_item(reserve_item_id, reserve_item_name, location_id, category_id,
              total_qty, inventory_qty, operation_start_date, operation_end_date, reserve_method_id,
              reserve_means_id, request_start_date, request_end_date, selection_means_id, target_id)
            VALUES (101, '소비 계약 교육', 101, 'education', 3, 3,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (102, '동시 신청', 101, 'education', 2, 2,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (103, '복구 신청', 101, 'education', 3, 3,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (104, '재전달 신청', 101, 'education', 5, 5,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (105, '보관 기간 검증', 101, 'education', 3, 3,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (106, '재고 판정 복구', 101, 'education', 5, 5,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit'),
             (107, '대기 신청 복구', 101, 'education', 2, 2,
              NOW() + INTERVAL 3 DAY, NOW() + INTERVAL 4 DAY, 'internet', 'realtime',
              NOW() - INTERVAL 1 DAY, NOW() + INTERVAL 2 DAY, 'fcfs', 'no-limit');
        """)

    def strand(client):
        # Hold the third request until the first two decisions are queued without a consumer.
        with hold_stock(107):
            with hold_stock(106):
                client.stdin.write('submit\n')
                client.stdin.flush()
                assert client.stdout.readline().strip() == 'submitted'
                probe('queued')
                docker('kill', network + '-reserve-request-service', stdout=sp.DEVNULL)
            probe('split')
            docker('kill', network + '-reserve-item-service', stdout=sp.DEVNULL)
        return json.loads(probe('stranded'))

    def restore(expected, snapshot, client):
        old_volume = data_volume(broker_id, '/var/lib/rabbitmq')
        attachments.capture(sql)

        def after_cutoff():
            client.stdin.write('after-cutoff\n')
            client.stdin.flush()
            assert client.stdout.readline().strip() == 'uploaded'
            docker('stop', '-t', '15', *(network + '-' + name for name in APPS), stdout=sp.DEVNULL)
            attachments.capture_later(sql)

        def discard_stores():
            # MySQL has already gone. Remove the portal and external volume before any restore.
            attachments.discard()
            containers.remove(network + '-portal-service')
            docker('rm', '-fv', broker_id, stdout=sp.DEVNULL)
            containers.remove(network + '-rabbitmq')
            if volume_present(old_volume):
                raise RuntimeError('Original broker volume survived removal')

        recovered = database.recover(snapshot, after_cutoff=after_cutoff, on_loss=discard_stores)
        replacement = start_broker()
        assert data_volume(replacement, '/var/lib/rabbitmq') != old_volume
        probe('blank')
        assert upgrade(sql) == [], 'Restored result tables need migration'
        for name in APPS[:3]:
            docker('start', network + '-' + name, stdout=sp.DEVNULL)
            probe(name)
        launch('portal-service')
        docker('start', *(network + '-' + name for name in ROUTES if name != 'portal-service'), stdout=sp.DEVNULL)
        assert json.loads(probe('all')) == expected, 'API or registry changed after restoration'
        probe('rejoined')
        return recovered

    def reconcile(loss):
        orders, decisions = pending_bookings(sql)
        assert sorted(decisions) == [0, 1] and len(orders) == 3
        assert len(orders) - len(decisions) == loss['lostRequests'] and len(decisions) == loss['lostResults']
        stock = 'SELECT inventory_qty FROM reserve_item WHERE reserve_item_id IN (106,107) ORDER BY reserve_item_id;'
        assert sql(stock).split() == ['3', '2']
        docker('run', '--rm', '-i', '--network', network, '-e', 'BUS_PASSWORD',
               '-v', f'{ROOT}/verification/live:/live:ro', PY, 'python', '-B', '/live/broker_recovery.py',
               env={**os.environ, 'BUS_PASSWORD': credentials['BUS_PASSWORD']}, input=json.dumps(orders))
        assert pending_bookings(sql) == ([], []), 'Reconciliation left requests eligible for another pass'
        remaining = list(map(int, sql(stock).split()))
        assert remaining == [3, 1]
        state = sql('''SELECT COUNT(*), SUM(i.accepted), SUM(i.accepted=s.accepted)
                       FROM reserve_inventory_result i JOIN reservation.reserve_stream_result s USING (reserve_id)
                       WHERE i.reserve_item_id IN (106,107);
                       SELECT COUNT(*), SUM(reserve_status_id='approve') FROM reservation.reserve
                       WHERE reserve_item_id IN (106,107);''')
        assert state.split() == ['3', '2', '3', '2', '2']
        loss.update(replayed=len(orders), remaining=remaining)
        return [order['reserveId'] for order in orders]

    def retention(evidence, finish_backup):
        # First bookings in a fresh broker: require acknowledgements for both deliveries on both queues.
        cmd = ['docker', 'run', '--rm', '-i', '--network', network, '-e', 'BUS_PASSWORD',
               '-v', f'{ROOT}/verification/live:/live:ro', PY, 'python', '-Bu', '/live/retention.py']
        with sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, text=True,
                      env={**os.environ, 'BUS_PASSWORD': credentials['BUS_PASSWORD']}) as client:
            approved, rejected = map(UUID, json.loads(client.stdout.readline()))
            probe('disposed', [str(approved), str(rejected)])
            snapshot = finish_backup()
            loss = strand(client)
            recovery = restore(evidence, snapshot, client)
            replayed = reconcile(loss)
            client.stdin.write('restored\n')
            client.stdin.flush()
            recovered = json.loads(client.stdout.readline())
            evidence['attachments'] = {**attachments.verify(), 'downloads': recovered.pop('downloads')}
            print('Verified external attachments:', evidence['attachments'], flush=True)
            evidence['dualLoss'] = {**loss, 'events': recovered.pop('resumed')}
            print('Verified simultaneous loss:', evidence['dualLoss'], flush=True)
            evidence['restore'] = {**recovery, **recovered}
            probe('disposed', [str(approved), str(rejected), *replayed])
            pair = f"('{approved}','{rejected}')"
            assert prune(sql, 30) == 0
            sql(f'''UPDATE reservation.reserve_stream_result SET recorded_at=NOW(6) - INTERVAL 31 DAY
                    WHERE reserve_id IN {pair};''')
            assert prune(sql, 30) == 2
            removed = prune(sql, 30, apply=True)
            assert removed == 2 and prune(sql, 30, apply=True) == 0
            # Enough stock for either old request to succeed if the ledger were lost.
            sql('UPDATE reserve_item SET inventory_qty=3 WHERE reserve_item_id=105 AND inventory_qty=1;')
            client.stdin.write('pruned\n')
            client.stdin.flush()
            result = json.loads(client.stdout.readline())
        assert client.returncode == 0
        state = sql(f'''SELECT COUNT(*) FROM reservation.reserve_stream_result WHERE reserve_id IN {pair};
                        SELECT COUNT(*), SUM(reserve_id='{approved}' AND accepted=1),
                               SUM(reserve_id='{rejected}' AND accepted=0)
                        FROM reserve_inventory_result WHERE reserve_item_id=105;
                        SELECT COUNT(*), SUM(reserve_id='{approved}' AND reserve_status_id='approve')
                        FROM reservation.reserve WHERE reserve_item_id=105;''')
        assert state.split() == ['0', '2', '1', '1', '1', '1']
        result.update(removed=removed, keptDecisions=2)
        print('Verified retention:', result, flush=True)
        return result

    def reservation():
        result = docker('run', '--rm', '--network', network,
                        '-v', f'{ROOT}/verification/live:/live:ro', PY, 'python', '-B', '/live/reservation.py',
                        stdout=sp.PIPE)
        report = json.loads(result.stdout)
        booked = report.pop('ids')
        approved, rejected = map(UUID, booked)
        probe('disposed', booked)
        state = sql(f"""
            SELECT i.total_qty, i.inventory_qty, r.reserve_qty, r.reserve_status_id,
                   r.reserve_id = '{approved}', r.user_id = r.created_by, u.role_id
            FROM reserve_item i JOIN reservation.reserve r USING (reserve_item_id)
            JOIN user u ON u.user_id = r.user_id
            WHERE i.reserve_item_id = 101;
            SELECT COUNT(*) FROM reservation.reserve WHERE reserve_id = '{rejected}';
        """)
        fields = state.split()
        # User.role is persisted with EnumType.STRING, not as its Spring Security authority.
        expected = ['3', '1', '2', 'approve', '1', '1', 'USER', '0']
        if fields != expected:
            labels = ['total', 'remaining', 'quantity', 'status', 'reservation', 'owner', 'role', 'rejected rows']
            if len(fields) != len(expected):
                raise AssertionError('Expected one approved reservation and a rejected-row count')
            mismatches = [label for label, actual, wanted in zip(labels, fields, expected) if actual != wanted]
            raise AssertionError('MySQL reservation mismatch: ' + ', '.join(mismatches))
        report.update(remainingStock=int(fields[1]), requested=int(fields[2]), accepted=fields[3],
                      rejectedRows=int(fields[7]))
        return report

    def probe(stage, booked=None):
        env = {**os.environ, 'BOOT': boot, 'JDK': jdk, 'MARKER': marker, 'BOOKED': json.dumps(booked),
               'EUREKA_PASSWORD': credentials['EUREKA_PASSWORD'], 'BUS_PASSWORD': credentials['BUS_PASSWORD']}
        result = docker('run', '--rm', '--network', network, '-e', 'BOOT', '-e', 'JDK', '-e', 'MARKER',
                        '-e', 'EUREKA_PASSWORD', '-e', 'BUS_PASSWORD', '-e', 'BOOKED',
                        '-v', f'{ROOT}/verification/live:/live:ro', PY, 'python', '-B', '/live/probe.py', stage,
                        env=env, stdout=sp.PIPE)
        print(stage, result.stdout.strip(), flush=True)
        return result.stdout

    def redelivery():
        worker = network + '-reserve-item-service'
        requester = network + '-reserve-request-service'
        debugger = ['docker', 'exec', '-i', '-e', 'JAVA_TOOL_OPTIONS=', worker,
                    'java', '--add-modules', 'jdk.jdi', '/app/HoldPublish.java']
        portal = network + '-portal'
        subscriber = ['docker', 'exec', portal, 'node', '/browser/reconnect.mjs']

        def receive(process, expected, timeout=60):
            if not select([process.stdout], [], [], timeout)[0]:
                raise TimeoutError('Waiting for ' + expected)
            line = process.stdout.readline().strip()
            if not line or (expected != 'result' and line != expected):
                raise RuntimeError('Failed to observe ' + expected)
            return line

        def verify_stock(status):
            rows = sql('''SELECT i.inventory_qty, d.reserve_qty, d.accepted, r.reserve_status_id
                          FROM reserve_item i JOIN reserve_inventory_result d USING (reserve_item_id)
                          JOIN reservation.reserve r ON r.reserve_id=d.reserve_id AND r.reserve_item_id=i.reserve_item_id
                          WHERE i.reserve_item_id=104;''')
            assert rows.split() == ['3', '2', '1', status], 'Unexpected stock or booking state at ' + status

        with sp.Popen(debugger, stdin=sp.PIPE, stdout=sp.PIPE, text=True) as barrier:
            receive(barrier, 'armed')
            with sp.Popen(subscriber, stdout=sp.PIPE, text=True) as client:
                receive(barrier, 'committed')
                receive(client, 'connected')
                probe('in-flight')
                verify_stock('request')
                docker('kill', requester, worker, stdout=sp.DEVNULL)
                probe('requeued')
                verify_stock('request')
                docker('start', worker, stdout=sp.DEVNULL)
                probe('redelivered')
                verify_stock('request')
                docker('start', requester, stdout=sp.DEVNULL)
                probe('rejoined')
                result = json.loads(receive(client, 'result', 200))
            assert client.returncode == 0
        reservation_id = str(UUID(result['id']))
        probe('disposed', [reservation_id])
        verify_stock('approve')
        assert sql(f'''SELECT COUNT(*), SUM(r.reserve_id='{reservation_id}'), SUM(s.accepted)
                       FROM reservation.reserve r LEFT JOIN reservation.reserve_stream_result s USING (reserve_id)
                       WHERE r.reserve_item_id=104;''').split() == ['1', '1', '1']
        assert result['detail'] and result['posts'] == 1 and result['attempts'] >= 2 and result['connections'] >= 2
        screenshots = ROOT / 'backend/apigateway/build/browser'
        screenshots.mkdir(exist_ok=True)
        for name in ('complete', 'detail'):
            docker('cp', f'{portal}:/tmp/{name}.png', str(screenshots / f'{name}-{boot}-{jdk}.png'))
        print('Portal SSE attempts:', result['attempts'], 'connections:', result['connections'], flush=True)
        return {'initialStock': 5, 'remaining': 3, 'deducted': 2, 'approved': 1, 'reconnected': True,
                'browserPosts': result['posts'], 'browserDetail': result['detail']}

    def exercise(scenario):
        race = scenario == 'race'
        item, stock = (102, 2) if race else (103, 3)
        if race:
            launch('reserve-item-service', 'reserve-item-peer')
            probe('replicas')

        def pending(count, inventory):
            rows = sql(f"""SELECT i.inventory_qty, COUNT(*), COUNT(DISTINCT r.user_id),
                               SUM(r.reserve_status_id='request'), SUM(r.reserve_qty)
                           FROM reserve_item i JOIN reservation.reserve r USING (reserve_item_id)
                           WHERE i.reserve_item_id={item} GROUP BY i.inventory_qty;""")
            assert rows.split() == [str(inventory)] + [str(count)] * 4, 'Unexpected pending orders or inventory'

        def advance():
            client.stdin.write('continue\n')
            client.stdin.flush()

        def receive():
            if not select([client.stdout], [], [], 100)[0]:
                raise TimeoutError('No response from ' + scenario)
            line = client.stdout.readline()
            if not line:
                raise RuntimeError('Booking client exited during ' + scenario)
            return json.loads(line)

        worker = network + '-reserve-item-service'
        requester = network + '-reserve-request-service'
        cmd = ['docker', 'run', '--rm', '-i', '--network', network, '-v', f'{ROOT}/verification/live:/live:ro',
               PY, 'python', '-Bu', '/live/recovery.py', scenario]
        with sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, text=True) as client:
            assert receive() == 'ready'
            with hold_stock(item):
                advance()
                stage = 'contending' if race else 'in-flight'
                assert receive() == stage
                probe(stage)
                # Both replicas must reach the locked item, not just accept simultaneous HTTP requests.
                query = """SELECT COUNT(*) FROM information_schema.processlist WHERE id<>CONNECTION_ID()
                           AND db='msaportal' AND LOWER(info) LIKE '%reserve_item%for update%'"""
                ready('blocked stock transactions', lambda: int(sql(query)) >= (2 if race else 1), 10)
                pending(4 if race else 1, stock)
                if not race:
                    docker('kill', worker, stdout=sp.DEVNULL)
                    probe('requeued')
            if not race:
                advance()
                offline = receive()
                assert offline == {'stage': 'offline', 'detail': 503}
                docker('kill', requester, stdout=sp.DEVNULL)
                probe('offline')
                docker('restart', network + '-rabbitmq', stdout=sp.DEVNULL)
                probe('offline')
                pending(2, 3)
                docker('start', worker, stdout=sp.DEVNULL)
                probe('outcomes')
                pending(2, 1)
                docker('start', requester, stdout=sp.DEVNULL)
                probe('rejoined')
            advance()
            events = receive()
        assert client.returncode == 0
        winners = {str(UUID(key)) for key, accepted in events.items() if accepted}
        assert len(winners) == stock
        probe('disposed', list(events))
        probe('replicas' if race else 'rejoined')
        rows = sql(f"""SELECT r.reserve_id, r.reserve_status_id, r.reserve_qty, r.user_id=r.created_by, i.inventory_qty
                       FROM reservation.reserve r JOIN reserve_item i USING (reserve_item_id)
                       WHERE i.reserve_item_id={item};""")
        assert {tuple(row.split()) for row in rows.splitlines()} == {
            (key, 'approve', '1', '1', '0') for key in winners}, 'Stored bookings differ from SSE outcomes'
        summary = {'approved': len(winners), 'declined': len(events) - len(winners), 'remaining': 0}
        summary['consumers' if race else 'recovered'] = 2
        if not race:
            summary['outageDetail'] = offline['detail']
        print('Verified', scenario, summary, flush=True)
        return summary

    portal_image = network + '-portal:live'
    docker('network', 'create', '--internal', network, stdout=sp.DEVNULL)
    try:
        docker('build', '-t', portal_image, '-f', str(ROOT / 'verification/live/Portal.Dockerfile'),
               str(ROOT / 'frontend/portal'))
        start('portal', portal_image, {}, '--shm-size=512m',
              '-v', f'{ROOT}/verification/live/reconnect.mjs:/browser/reconnect.mjs:ro')
        database.start(initialize=True)
        broker_id = start_broker()
        start('zipkin', TRACE, {'JAVA_OPTS': '-XX:ActiveProcessorCount=2 -Xmx256m'})
        mail_password = start_mail(start, folder)
        probe('infra')
        sql('SELECT board_no FROM board WHERE board_no=1; SELECT reserve_id FROM reservation.reserve LIMIT 1;')
        for name in APPS[:3]:
            launch(name)
            probe(name)
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(workers.map(launch, ROUTES))
        evidence = json.loads(probe('all'))
        assert upgrade(sql) == [], 'Initial MySQL schema needs migration'
        with database.snapshot() as finish_backup:
            seed()
            database.query('FLUSH BINARY LOGS;')
            evidence['retention'] = retention(evidence, finish_backup)
        evidence['reservation'] = reservation()
        print('Verified reservation:', evidence['reservation'], flush=True)
        evidence['redelivery'] = redelivery()
        evidence['recovery'] = exercise('recovery')
        evidence['race'] = exercise('race')
        for container in containers:
            if docker('inspect', '-f', '{{.State.Running}}', container, stdout=sp.PIPE).stdout.strip() != 'true':
                raise RuntimeError('Stopped container: ' + container)
        output = ROOT / 'backend' / 'apigateway' / 'build' / f'result-{boot}-{jdk}.json'
        output.write_text(json.dumps(evidence, sort_keys=True) + '\n')
    except Exception:
        # Do not upload raw logs, configuration responses, credentials or SQL records.
        for container in containers:
            logs = sp.run(['docker', 'logs', '--tail', '500', container], capture_output=True, text=True)
            causes = re.findall(r'(?:Caused by: |^)([\w.]+(?:Exception|Error))\b', logs.stdout + logs.stderr, re.M)
            print(container[len(network)+1:], sorted(set(causes))[:10], flush=True)
            if os.getenv('LOCAL_DIAGNOSTICS'):
                file = Path(os.environ['LOCAL_DIAGNOSTICS']) / (container[len(network)+1:] + '.log')
                file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with open(file, 'w', opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
                    out.write(logs.stdout + logs.stderr)
        raise
    finally:
        database.close()
        if containers:
            docker('rm', '-fv', *containers, stdout=sp.DEVNULL)
        docker('network', 'rm', network, stdout=sp.DEVNULL)
        if sp.run(['docker', 'image', 'inspect', portal_image], capture_output=True).returncode == 0:
            docker('image', 'rm', portal_image, stdout=sp.DEVNULL)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('boot', choices=['4.1.4', '4.2.1'])
    parser.add_argument('jdk', choices=['17', '21', '25'])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.boot, args.jdk, Path(tmp))

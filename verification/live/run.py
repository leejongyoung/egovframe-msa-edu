"""Run all nine applications without publishing host ports or using shared volumes."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import tempfile
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

from probe import ROUTES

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
    network = 'msa-' + secrets.token_hex(7)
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
              'EUREKA_INSTANCE_LEASERENEWALINTERVALINSECONDS': '5'}

    def start(name, image, env, *options, command=()):
        container = network + '-' + name
        args = ['run', '-d', '--name', container, '--network', network, '--network-alias', name]
        for key in env:
            args.extend(['-e', key])
        docker(*args, *options, image, *command, env={**os.environ, **env}, stdout=sp.DEVNULL)
        containers.append(container)

    def launch(name):
        env = dict(common)
        options = ['-w', '/app', '-v', f'{jars[name]}:/app/service.jar:ro']
        if name == 'config':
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
        elif name == 'user-service':
            options += ['-v', f'{folder}/trust.p12:/app/trust.p12:ro']
            env['JAVA_TOOL_OPTIONS'] = '-Djavax.net.ssl.trustStore=/app/trust.p12 -Djavax.net.ssl.trustStorePassword=changeit'
        start(name, jvm, env, *options, command=['java', '-XX:ActiveProcessorCount=2', '-XX:TieredStopAtLevel=1', '-Xms64m', '-Xmx440m',
                                                '-Xss512k', '-jar', 'service.jar'])

    def probe(stage):
        env = {**os.environ, 'BOOT': boot, 'JDK': jdk, 'MARKER': marker,
               'EUREKA_PASSWORD': credentials['EUREKA_PASSWORD'], 'BUS_PASSWORD': credentials['BUS_PASSWORD']}
        result = docker('run', '--rm', '-i', '--network', network, '-e', 'BOOT', '-e', 'JDK', '-e', 'MARKER',
                        '-e', 'EUREKA_PASSWORD', '-e', 'BUS_PASSWORD', PY, 'python', '-', stage,
                        env=env, input=Path(__file__).with_name('probe.py').read_text(), stdout=sp.PIPE)
        print(stage, result.stdout.strip(), flush=True)
        return result.stdout

    docker('network', 'create', '--internal', network, stdout=sp.DEVNULL)
    try:
        start('mysql', DB, {'MYSQL_USER': 'msaportal', 'MYSQL_DATABASE': 'msaportal',
                            'MYSQL_PASSWORD': credentials['DB_PASSWORD'], 'MYSQL_RANDOM_ROOT_PASSWORD': 'yes',
                            'TZ': 'Asia/Seoul'}, '-v', f'{ROOT}/docker-compose/mysql/init:/docker-entrypoint-initdb.d:ro',
              command=['--character-set-server=utf8mb4', '--collation-server=utf8mb4_unicode_ci'])
        start('rabbitmq', BUS, {'RABBITMQ_DEFAULT_USER': 'bus', 'RABBITMQ_DEFAULT_PASS': credentials['BUS_PASSWORD'],
                                'RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS': '+S 2:2'})
        start('zipkin', TRACE, {'JAVA_OPTS': '-XX:ActiveProcessorCount=2 -Xmx256m'})
        mail_password = start_mail(start, folder)
        probe('infra')
        docker('exec', network + '-mysql', 'sh', '-ec',
               'MYSQL_PWD="$MYSQL_PASSWORD" mysql -h127.0.0.1 -u"$MYSQL_USER" -N -e "SELECT board_no FROM msaportal.board WHERE board_no=1; SHOW TABLES IN reservation"',
               stdout=sp.DEVNULL)
        for name in APPS[:3]:
            launch(name)
            probe(name)
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(workers.map(launch, ROUTES))
        evidence = probe('all')
        for container in containers:
            if docker('inspect', '-f', '{{.State.Running}}', container, stdout=sp.PIPE).stdout.strip() != 'true':
                raise RuntimeError('Stopped container: ' + container)
        output = ROOT / 'backend' / 'apigateway' / 'build' / f'result-{boot}-{jdk}.json'
        output.write_text(evidence)
    except Exception:
        # Do not upload raw logs, configuration responses, credentials or SQL records.
        for container in containers:
            logs = sp.run(['docker', 'logs', '--tail', '500', container], capture_output=True, text=True)
            causes = re.findall(r'(?:Caused by: |^)([\w.]+(?:Exception|Error))\b', logs.stdout + logs.stderr, re.M)
            print(container[len(network)+1:], sorted(set(causes))[:10], flush=True)
            if os.getenv('LOCAL_DIAGNOSTICS'):
                file = Path(os.environ['LOCAL_DIAGNOSTICS']) / (container[len(network)+1:] + '.log')
                with open(file, 'w', opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
                    out.write(logs.stdout + logs.stderr)
        raise
    finally:
        if containers:
            docker('rm', '-fv', *containers, stdout=sp.DEVNULL)
        docker('network', 'rm', network, stdout=sp.DEVNULL)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('boot', choices=['4.1.4', '4.2.1'])
    parser.add_argument('jdk', choices=['17', '21', '25'])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.boot, args.jdk, Path(tmp))

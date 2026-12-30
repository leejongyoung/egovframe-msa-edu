"""Rehearse migration on an isolated MySQL instance with no host ports or existing volumes."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess as sp
import sys

from probe import ready

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'docker-compose/mysql'))
from reservation_results import BATCH, INVENTORY, STREAM, prune, upgrade


def rehearse(sql):
    item_schema = (ROOT / 'backend/reserve-item-service/src/main/resources/schema.sql').read_text()
    request_schema = (ROOT / 'backend/reserve-request-service/src/main/resources/schema.sql').read_text()
    sql('CREATE DATABASE msaportal; CREATE DATABASE reservation; USE msaportal; ' + item_schema
        + 'USE reservation; ' + request_schema)
    assert upgrade(sql) == []
    # Preserve the initial tables to compare the upgrade path with a clean install.
    sql(f'''RENAME TABLE {INVENTORY} TO msaportal.initial_inventory, {STREAM} TO reservation.initial_stream;
        INSERT INTO msaportal.reserve_item(reserve_item_id, inventory_qty) VALUES (7, 13);
        INSERT INTO reservation.reserve(reserve_id, reserve_status_id) VALUES ('pending','request'),('approved','approve');''')
    steps = upgrade(sql)
    assert len(steps) == 2 and upgrade(sql) == steps
    # MySQL DDL commits implicitly. Resume after only the first table was created.
    sql(steps[0] + ';')
    assert upgrade(sql, apply=True) == steps[1:]
    assert upgrade(sql, apply=True) == []
    sql(f'''RENAME TABLE {STREAM} TO reservation.upgraded_stream;
        CREATE TABLE {STREAM} (reserve_id VARCHAR(255) PRIMARY KEY, user_id VARCHAR(255) NOT NULL,
                               accepted BOOLEAN NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        INSERT INTO {INVENTORY} VALUES ('approved',7,2,1),('rejected',7,2,0),('pending',7,1,1),('mismatch',7,1,0);
        INSERT INTO {STREAM} VALUES ('approved','owner',1),('rejected','owner',0);''')
    before = int(sql('SELECT UNIX_TIMESTAMP();'))
    assert len(upgrade(sql, apply=True)) == 1 and upgrade(sql, apply=True) == []
    assert sql(f'''SELECT COUNT(*), SUM(accepted) FROM {STREAM}
                   WHERE user_id='owner' AND UNIX_TIMESTAMP(recorded_at)>={before};''').split() == ['2', '1']
    # Old writers still omit the new column after an application rollback.
    sql(f"INSERT INTO {STREAM} (reserve_id,user_id,accepted) VALUES ('recent','owner',1);")
    assert prune(sql, 30) == 0
    assert sql('SELECT inventory_qty FROM msaportal.reserve_item WHERE reserve_item_id=7;') == '13'
    assert sql('SELECT COUNT(*) FROM reservation.reserve;') == '2'
    for invalid in (0, -1, 1.5, 36501):
        try:
            prune(sql, invalid, apply=True)
        except ValueError:
            continue
        raise AssertionError('Invalid retention window accepted')

    def at_cutoff(statement):
        return sql("SET SESSION time_zone='+09:00'; SET timestamp=1900000000; " + statement)

    at_cutoff(f'''SET SESSION time_zone='+00:00';
        INSERT INTO {INVENTORY} VALUES ('boundary',7,1,1),('recent',7,1,1);
        INSERT INTO {STREAM} (reserve_id,user_id,accepted) VALUES
            ('pending','owner',1),('mismatch','owner',1),('no-ledger','owner',1),('boundary','owner',1);
        UPDATE {STREAM} SET recorded_at=CURRENT_TIMESTAMP(6) - INTERVAL 30 DAY - INTERVAL 1 MICROSECOND;
        UPDATE {STREAM} SET recorded_at=CURRENT_TIMESTAMP(6) - INTERVAL 30 DAY WHERE reserve_id='boundary';
        UPDATE {STREAM} SET recorded_at=CURRENT_TIMESTAMP(6) WHERE reserve_id='recent';''')
    assert prune(at_cutoff, 30) == 2
    assert prune(lambda q: at_cutoff('START TRANSACTION; ' + q + ' ROLLBACK;'), 30, apply=True) == 2
    assert prune(at_cutoff, 30) == 2 and prune(at_cutoff, 30, apply=True) == 2
    assert sql(f'SELECT reserve_id FROM {STREAM} ORDER BY reserve_id;').split() == [
        'boundary', 'mismatch', 'no-ledger', 'pending', 'recent']
    assert sql(f'SELECT COUNT(*) FROM {INVENTORY};') == '6'
    values = ','.join(f"('batch-{i:04}',7,1,1)" for i in range(BATCH + 1))
    at_cutoff(f'''INSERT INTO {INVENTORY} VALUES {values};
        INSERT INTO {STREAM} (reserve_id,user_id,accepted,recorded_at)
        SELECT reserve_id,'owner',accepted,CURRENT_TIMESTAMP(6) - INTERVAL 31 DAY
          FROM {INVENTORY} WHERE reserve_id LIKE 'batch-%';''')
    assert [prune(at_cutoff, 30, apply=True) for _ in range(3)] == [BATCH, 1, 0]
    assert sql(f'SELECT COUNT(*) FROM {INVENTORY};') == str(BATCH + 7)
    sql(f'ALTER TABLE {STREAM} DROP PRIMARY KEY;')
    try:
        upgrade(sql, apply=True)
    except ValueError as error:
        assert 'primary key' in str(error)
    else:
        raise AssertionError('An incompatible result schema must stop the upgrade')
    print('Verified fresh, interrupted and legacy upgrades; rollback; protected results; cutoff; batches:', BATCH, 1, 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version', choices=['5.7', '8.4'])
    args = parser.parse_args()
    container = sp.check_output(['docker', 'run', '-d', '--network', 'none', '-e', 'MYSQL_ROOT_PASSWORD',
                                 'mysql:' + args.version], env={**os.environ,
                                 'MYSQL_ROOT_PASSWORD': secrets.token_hex(24)}, text=True).strip()
    client = ['docker', 'exec', '-i', container, 'sh', '-ec',
              'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP -h127.0.0.1 -uroot -BN --default-character-set=utf8mb4']

    def query(statement):
        return sp.run(client, input=statement, text=True, stdout=sp.PIPE, check=True).stdout.rstrip('\n')

    try:
        ready('disposable MySQL', lambda: sp.run(client, input='SELECT 1;', text=True, capture_output=True).returncode == 0)
        print('MySQL:', query('SELECT VERSION();'))
        rehearse(query)
    finally:
        sp.run(['docker', 'rm', '-fv', container], check=True, stdout=sp.DEVNULL)

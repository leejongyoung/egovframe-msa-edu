"""Operate on an existing MySQL instance, never the database initialization dumps.

Run upgrade before switching consumers. Drain old messages first: previous inventory
changes cannot be inferred from the current stock. Roll back the application, not
these additive tables. Run prune only with an approved replay window and backup.
Each invocation processes at most one batch; the inventory ledger never expires.
"""
import argparse
import subprocess

INVENTORY = 'msaportal.reserve_inventory_result'
STREAM = 'reservation.reserve_stream_result'
STAMP = 'recorded_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)'
INDEX = 'INDEX stream_expiry (recorded_at, reserve_id)'
BATCH = 500


def plan(sql):
    rows = sql("""SELECT CONCAT(t.table_schema, '.', t.table_name), t.engine, c.column_name,
                         c.data_type, c.is_nullable, c.column_key, COALESCE(c.character_maximum_length, 0),
                         COALESCE(c.datetime_precision, 0), COALESCE(c.column_default, '-'), c.extra
                  FROM information_schema.tables t JOIN information_schema.columns c
                    ON c.table_schema=t.table_schema AND c.table_name=t.table_name
                  WHERE (t.table_schema='reservation' AND t.table_name IN ('reserve','reserve_stream_result'))
                     OR (t.table_schema='msaportal' AND t.table_name IN ('reserve_item','reserve_inventory_result'));""")
    tables = {}
    for row in rows.splitlines():
        table, engine, column, kind, nullable, key, length, precision, default, extra = (row + '\t').split('\t')[:10]
        if engine != 'InnoDB':
            raise ValueError('Expected InnoDB: ' + table)
        tables.setdefault(table, {})[column] = (kind, nullable, key, length, precision, default.lower(), extra.lower())
    for table, key in [('msaportal.reserve_item', 'reserve_item_id'), ('reservation.reserve', 'reserve_id'),
                       (INVENTORY, 'reserve_id'), (STREAM, 'reserve_id')]:
        if table in (STREAM, INVENTORY) and table not in tables:
            continue
        cols = tables.get(table, {})
        if [name for name, spec in cols.items() if spec[2] == 'PRI'] != [key]:
            raise ValueError('Missing table or incompatible primary key: ' + table)
    if 'reserve_status_id' not in tables['reservation.reserve'] or 'inventory_qty' not in tables['msaportal.reserve_item']:
        raise ValueError('Missing reservation or stock columns')

    steps = []
    for table, fields in [(INVENTORY, {'reserve_item_id': 'bigint', 'reserve_qty': 'int'}),
                          (STREAM, {'user_id': 'varchar'})]:
        if table not in tables:
            continue
        for name, kind in dict(fields, reserve_id='varchar', accepted='tinyint').items():
            spec = tables[table].get(name)
            if not spec or spec[:2] != (kind, 'NO') or (kind == 'varchar' and spec[3] != '255'):
                raise ValueError(f'Incompatible column: {table}.{name}')
    if INVENTORY not in tables:
        steps.append(f'''CREATE TABLE {INVENTORY} (reserve_id VARCHAR(255) PRIMARY KEY,
            reserve_item_id BIGINT NOT NULL, reserve_qty INT NOT NULL, accepted BOOLEAN NOT NULL)
            ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''')
    if STREAM not in tables:
        steps.append(f'''CREATE TABLE {STREAM} (reserve_id VARCHAR(255) PRIMARY KEY,
            user_id VARCHAR(255) NOT NULL, accepted BOOLEAN NOT NULL, {STAMP}, {INDEX})
            ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''')
    else:
        additions = []
        stamp = tables[STREAM].get('recorded_at')
        if not stamp:
            # Existing rows get the migration time, never an estimated booking time.
            additions.append('ADD COLUMN ' + STAMP)
        elif (stamp[:2] != ('timestamp', 'NO') or stamp[4:6] != ('6', 'current_timestamp(6)')
              or 'on update' in stamp[6]):
            raise ValueError('Incompatible result timestamp')
        index = sql("""SELECT column_name FROM information_schema.statistics
                       WHERE table_schema='reservation' AND table_name='reserve_stream_result'
                         AND index_name='stream_expiry' ORDER BY seq_in_index;""")
        if not index:
            additions.append('ADD ' + INDEX)
        elif index.splitlines() != ['recorded_at', 'reserve_id']:
            raise ValueError('Incompatible stream_expiry index')
        if additions:
            steps.append(f'ALTER TABLE {STREAM} ' + ', '.join(additions) + ', ALGORITHM=INPLACE, LOCK=NONE')
    return steps


def upgrade(sql, apply=False):
    steps = plan(sql)
    if apply:
        for statement in steps:
            sql('SET SESSION lock_wait_timeout=5; ' + statement + ';')
        if steps and plan(sql):
            raise RuntimeError('Incomplete migration')
    return steps


def prune(sql, days, apply=False):
    if type(days) is not int or not 1 <= days <= 36500:
        raise ValueError('Specify an approved retention window of 1 to 36500 whole days')
    if plan(sql):
        raise ValueError('Apply the reservation result upgrade first')
    # Do not touch pending requests or decisions without a matching durable ledger entry.
    candidates = f'''FROM {STREAM}
        WHERE recorded_at < CURRENT_TIMESTAMP(6) - INTERVAL {days} DAY
          AND EXISTS (SELECT 1 FROM {INVENTORY} i
                      WHERE i.reserve_id=reserve_stream_result.reserve_id AND i.accepted=reserve_stream_result.accepted)
          AND NOT EXISTS (SELECT 1 FROM reservation.reserve r
                          WHERE r.reserve_id=reserve_stream_result.reserve_id AND r.reserve_status_id='request')
        ORDER BY recorded_at, reserve_id LIMIT {BATCH}'''
    if apply:
        statement = f'SET SESSION innodb_lock_wait_timeout=5; DELETE {candidates}; SELECT ROW_COUNT();'
    else:
        statement = f'SELECT COUNT(*) FROM (SELECT reserve_id {candidates}) AS batch;'
    return int(sql("SET SESSION time_zone='+00:00'; " + statement))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--defaults-file', required=True, help='Protected mysql client configuration file')
    parser.add_argument('--host', required=True)
    parser.add_argument('--apply', action='store_true', help='Without this flag only preview changes')
    commands = parser.add_subparsers(dest='operation', required=True)
    commands.add_parser('upgrade')
    commands.add_parser('prune').add_argument('--keep-days', required=True, type=int)
    args = parser.parse_args()

    def query(statement):
        return subprocess.run(['mysql', '--defaults-file=' + args.defaults_file, '--protocol=TCP',
                               '--host=' + args.host, '--batch', '--skip-column-names', '--connect-timeout=5'],
                              text=True, input=statement, stdout=subprocess.PIPE, check=True).stdout.rstrip('\n')

    if args.operation == 'upgrade':
        changes = upgrade(query, args.apply)
        print('Applied:' if args.apply else 'Planned:', len(changes), *changes, sep='\n')
    else:
        print('Removed:' if args.apply else 'Eligible in next batch:', prune(query, args.keep_days, args.apply))

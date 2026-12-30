"""Run inside the isolated network. Keep each user's login in this process across restarts."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
from threading import Barrier
from urllib.error import HTTPError
from uuid import UUID

from reservation import ITEM, REQUESTS, RESERVES, fetch, login, outcome, payload_for, rejected_detail


def checkpoint(stage):
    print(json.dumps(stage))
    if input() != 'continue':
        raise RuntimeError('Unexpected recovery command')


def run(scenario):
    race = scenario == 'race'
    item_id, stock, users = (102, 2, 4) if race else (103, 3, 3)
    url = ITEM.rsplit('/', 1)[0] + '/' + str(item_id)
    with ThreadPoolExecutor(max_workers=users) as pool:
        accounts = list(pool.map(lambda _: login(), range(users)))
        assert len({owner for _, owner in accounts}) == users
        item = fetch(url, bearer=accounts[0][0])
        assert item['inventoryQty'] == stock and item['reserveItemId'] == item_id
        payload = payload_for(item, 1)
        barrier = Barrier(users, timeout=15) if race else None

        def submit(account):
            bearer, owner = account
            if barrier:
                barrier.wait()
            created = fetch(REQUESTS, payload=payload, bearer=bearer, status=201)
            assert (created['userId'], created['reserveItemId'], created['reserveQty']) == (owner, item_id, 1)
            return str(UUID(created['reserveId']))

        def observe(pair):
            (bearer, owner), reservation = pair
            accepted = outcome(reservation, bearer)
            if accepted:
                detail = fetch(RESERVES + reservation, bearer=bearer)
                assert (detail['reserveId'], detail['userId'], detail['reserveItemId'], detail['reserveQty'],
                        detail['reserveStatusId']) == (reservation, owner, item_id, 1, 'approve')
            else:
                rejected_detail(reservation, bearer)
            return accepted

        checkpoint('ready')
        if race:
            ids = list(pool.map(submit, accounts))
            checkpoint('contending')
            decisions = list(pool.map(observe, zip(accounts, ids)))
        else:
            ids = [submit(accounts[0])]
            checkpoint('in-flight')
            # The booking is committed, but the item worker is still stopped.
            try:
                fetch(RESERVES + ids[0], bearer=accounts[0][0])
            except HTTPError as error:
                with error:
                    outage = json.load(error)
                    assert error.code == outage['status'] == 503 and outage['code'] == 'E503'
                    assert outage['errors'] == [] and 'reserveItem' not in outage
            else:
                raise AssertionError('Unexpected partial detail during the item outage')
            ids.append(submit(accounts[1]))
            checkpoint({'stage': 'offline', 'detail': outage['status']})
            decisions = list(pool.map(observe, zip(accounts, ids)))
            assert decisions == [True, True] and fetch(url, bearer=accounts[0][0])['inventoryQty'] == 1
            ids.append(submit(accounts[2]))
            decisions.append(observe((accounts[2], ids[-1])))
        assert len(set(ids)) == users
        assert sum(decisions) == stock, f'{scenario}: approved {sum(decisions)} of {users}, stock {stock}'
        assert fetch(url, bearer=accounts[0][0])['inventoryQty'] == 0
        print(json.dumps(dict(zip(ids, decisions))))


if __name__ == '__main__':
    run(sys.argv[1])

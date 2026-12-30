// Runs inside the isolated Docker network. Only the portal module may reconnect.
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { channel } from 'node:diagnostics_channel'
import { reservationStream } from '/portal/reservationStream.ts'

const gateway = 'http://apigateway:8000'
const account = { email: `${randomBytes(8).toString('hex')}@example.invalid`, password: `Q7!${randomBytes(7).toString('hex')}` }
async function post(path, data, status, headers = {}) {
  const response = await fetch(gateway + path, {
    method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify(data), signal: AbortSignal.timeout(30000),
  })
  assert.equal(response.status, status)
  return response
}

const join = await post('/user-service/api/v1/users/join', { ...account, userName: '재연결검증' }, 201)
assert.equal(await join.json(), true)
const login = await post('/user-service/login', account, 200)
assert.ok(login.headers.has('access-token') && login.headers.has('token-id'))
const auth = { Authorization: `Bearer ${login.headers.get('access-token')}` }
const requests = '/reserve-request-service/api/v1/requests'
const order = await (await post(requests, {
  reserveItemId: 104, locationId: 101, categoryId: 'education', reserveQty: 2,
  reservePurposeContent: '재연결 신청', userContactNo: '010-0000-0000', userEmail: account.email,
}, 201, auth)).json()
assert.ok(order.userId === login.headers.get('token-id'))
assert.equal(order.reserveQty, 2)
const path = `${requests}/direct/${encodeURIComponent(order.reserveId)}`
let attempts = 0
let connections = 0
channel('undici:request:headers').subscribe(({ request, response }) => {
  if (request.path !== path || response.statusCode !== 200) return
  connections++
  if (connections === 1) console.log('connected')
})
const decision = await reservationStream(gateway + path, () => {
  attempts++
  return auth
}, AbortSignal.timeout(200000))
assert.equal(decision, true)
assert.ok(attempts >= 2 && connections >= 2, 'The open SSE connection was not re-established')
const detail = await fetch(`${gateway}/reserve-check-service/api/v1/reserves/${order.reserveId}`, { headers: auth })
assert.equal(detail.status, 200)
const saved = await detail.json()
assert.ok(saved.reserveId === order.reserveId && saved.userId === order.userId)
assert.equal(saved.reserveStatusId, 'approve')
assert.equal(saved.reserveItem.inventoryQty, 3)
console.log(JSON.stringify({ id: order.reserveId, decision, attempts, connections }))

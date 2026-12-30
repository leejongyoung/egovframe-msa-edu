// A real browser submits the form once. Only the portal is allowed to retry the stream.
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { chromium } from 'playwright-core'

const origin = 'http://127.0.0.1:3000'
const requestUrl = `${origin}/server/reserve-request-service/api/v1/requests`
const relay = `${origin}/api/reserve-event/`
const browser = await chromium.launch({ executablePath: '/usr/bin/chromium' })
const page = await browser.newPage({ baseURL: origin, locale: 'ko-KR', timezoneId: 'Asia/Seoul' })
let stage = 'join'
let posts = 0
let detailRequests = 0
const streams = []
const responses = []
const uiErrors = []
page.on('pageerror', error => uiErrors.push(error.name))
page.on('request', request => {
  if (request.method() === 'POST' && request.url() === requestUrl) posts++
  if (new URL(request.url()).pathname.match(/^\/_next\/data\/.+\/user\/reserve\/[^/]+\.json$/)) detailRequests++
  if (request.url().startsWith(relay) || request.url().includes('/requests/direct/')) streams.push(request)
})
page.on('response', response => {
  if (response.url().startsWith(relay)) responses.push(response)
  if (response.status() >= 400) console.error('HTTP', stage, response.status(), response.request().resourceType())
})

try {
  const email = `${randomBytes(8).toString('hex')}@example.invalid`
  const password = `Q7!${randomBytes(7).toString('hex')}`
  const joined = await page.request.post('/server/user-service/api/v1/users/join', {
    data: { email, password, userName: '재연결검증' },
  })
  assert.equal(joined.status(), 201)
  assert.equal(await joined.json(), true)

  stage = 'login'
  await page.goto('/auth/login')
  await page.locator('form input[name=email]').fill(email)
  await page.locator('form input[name=password]').fill(password)
  const login = page.waitForResponse(`${origin}/api/login/user-service/login`)
  await page.locator('section.login form button').click()
  assert.equal((await login).status(), 200)
  await page.waitForURL(`${origin}/`)

  stage = 'catalogue'
  await page.goto('/reserve/education/104')
  const item = page.locator('.table_view02')
  await item.getByText('재전달 신청', { exact: true }).waitFor()
  const apply = item.getByRole('link', { name: '예약신청', exact: true })
  await apply.click()
  stage = 'form'
  await item.locator('input[type=text][title]').fill('2')
  const inputs = item.locator('.inputTitle input[type=text]')
  await inputs.nth(0).fill('재연결 신청')
  await inputs.nth(1).fill('010-0000-0000')

  stage = 'submit'
  const submitted = page.waitForResponse(requestUrl)
  await apply.click()
  const receipt = await submitted
  assert.equal(receipt.status(), 201)
  const order = await receipt.json()
  assert.equal(order.reserveItemId, 104)
  assert.equal(order.reserveQty, 2)
  const id = order.reserveId
  const url = relay + encodeURIComponent(id)
  stage = 'first heartbeat'
  const first = await page.waitForResponse(url)
  assert.equal(first.status(), 200)
  assert.match(first.headers()['content-type'], /^text\/event-stream/)
  assert.match(first.headers()['cache-control'], /no-transform/)
  assert.equal(first.headers()['content-encoding'], undefined)
  assert.equal(await page.locator('.reserv').isVisible(), false)
  console.log('connected')

  stage = 'reconnect'
  assert.match(await first.text(), /data:\s*no news is good news/)
  const complete = page.locator('.reserv').filter({ hasText: '정상적으로 예약신청이 완료되었습니다.' })
  await complete.waitFor({ timeout: 200000 })
  const connections = responses.filter(response => response.status() === 200)
  assert.ok(connections.length >= 2 && connections[0] === first)
  assert.ok(streams.every(request => request.method() === 'GET' && request.url() === url))
  assert.ok(connections.every(response => response.headers()['content-type'].startsWith('text/event-stream')))
  await complete.screenshot({ path: '/tmp/complete.png' })

  stage = 'detail'
  const detail = `/user/reserve/${id}`
  const nextData = page.waitForResponse(response => {
    const url = new URL(response.url())
    return url.origin === origin && url.pathname.startsWith('/_next/data/') && url.pathname.endsWith(`${detail}.json`)
  })
  await page.locator(`.btn_center a[href="${detail}"]`).click()
  await page.waitForURL(origin + detail)
  const saved = (await (await nextData).json()).pageProps.initData
  assert.ok(saved.reserveId === id && saved.userId === order.userId)
  assert.equal(saved.reserveStatusId, 'approve')
  assert.equal(saved.reserveItem.inventoryQty, 3)
  for (const text of ['재전달 신청', '예약 완료', '2', '재연결 신청']) {
    await item.getByText(text, { exact: true }).waitFor()
  }
  await item.screenshot({ path: '/tmp/detail.png' })
  assert.equal(posts, 1)
  assert.equal(detailRequests, 1)
  assert.equal(uiErrors.length, 0)
  console.log(JSON.stringify({ id, attempts: streams.length, connections: connections.length, posts, detail: true }))
} catch (error) {
  // Never emit form values, session data, reservation identifiers or full URLs to CI logs.
  console.error('Browser check failed:', stage, error.name, 'page errors:', uiErrors, 'posts:', posts,
    'stream statuses:', responses.map(response => response.status()))
  process.exitCode = 1
} finally {
  await browser.close()
}

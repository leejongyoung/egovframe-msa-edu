/** @jest-environment node */
import { reservationStream } from '../reservationStream'

const url = '/api/reserve-event/123'
const headers = () => ({})

function stream(...chunks: string[]) {
  const encoder = new TextEncoder()
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(encoder.encode(chunk))
        }
        controller.close()
      },
    }),
  )
}

describe('reservationStream', () => {
  let request: jest.SpiedFunction<typeof fetch>
  let controller: AbortController

  beforeEach(() => {
    jest.useFakeTimers()
    request = jest.spyOn(globalThis, 'fetch')
    controller = new AbortController()
  })

  afterEach(() => {
    controller.abort()
    jest.restoreAllMocks()
    jest.useRealTimers()
  })

  it('EOF와 연결 오류, 5xx 이후 새 헤더로 같은 예약 결과만 구독합니다', async () => {
    let authorization = 'first'
    request
      .mockResolvedValueOnce(stream('data: false'))
      .mockRejectedValueOnce(new TypeError('network error'))
      .mockResolvedValueOnce(new Response(null, { status: 500 }))
      .mockResolvedValueOnce(new Response(null, { status: 502 }))
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 504 }))
      .mockResolvedValueOnce(
        stream(
          '\n\ndata:no news is good news\n\n: heartbeat\n\n',
          'data: false \n\ndata:  false\n\ndata:true\ndata:false\n\n',
          'event: result\r\nda',
          'ta: tr',
          'ue\r\n\r',
          '\ndata: false\r\n\r\n',
        ),
      )

    const result = reservationStream(
      url,
      () => ({ Authorization: authorization }),
      controller.signal,
    )
    authorization = 'refreshed'
    await jest.runAllTimersAsync()
    await expect(result).resolves.toBe(true)
    expect(request).toHaveBeenCalledTimes(7)
    request.mock.calls.forEach(([input, options], index) => {
      expect(input).toBe(url)
      expect(options.method).toBe('GET')
      expect(options.headers).toMatchObject({
        Accept: 'text/event-stream',
        Authorization: index === 0 ? 'first' : 'refreshed',
      })
    })
  })

  it('스트림 읽기 실패 후 다시 연결하고 첫 false에서 구독을 종료합니다', async () => {
    const cancel = jest.fn()
    request
      .mockResolvedValueOnce(
        new Response(
          new ReadableStream({
            start: source => source.error(new Error('disconnected')),
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          new ReadableStream({
            start(source) {
              source.enqueue(
                new TextEncoder().encode('data:false\n\ndata:true\n\n'),
              )
            },
            cancel,
          }),
        ),
      )

    const result = reservationStream(url, headers, controller.signal)
    await jest.runAllTimersAsync()
    await expect(result).resolves.toBe(false)
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it.each([401, 403])('HTTP %i이면 재시도하지 않습니다', async status => {
    request.mockResolvedValue(new Response(null, { status }))
    await expect(
      reservationStream(url, headers, controller.signal),
    ).rejects.toThrow(`HTTP ${status}`)
    expect(request).toHaveBeenCalledTimes(1)
    expect(jest.getTimerCount()).toBe(0)
  })

  it('재연결 대기 중 구독을 취소하면 즉시 중단합니다', async () => {
    request.mockResolvedValue(new Response(null, { status: 502 }))
    const result = reservationStream(url, headers, controller.signal)
    await jest.advanceTimersByTimeAsync(100)
    controller.abort()
    await expect(result).rejects.toBe(controller.signal.reason)
    expect(jest.getTimerCount()).toBe(0)
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('구독 중 취소하면 열린 스트림을 닫고 재연결하지 않습니다', async () => {
    const cancel = jest.fn()
    request.mockResolvedValue(new Response(new ReadableStream({ cancel })))
    const result = reservationStream(url, headers, controller.signal)
    await jest.advanceTimersByTimeAsync(0)
    controller.abort()
    await expect(result).rejects.toBe(controller.signal.reason)
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('2분간의 장애는 견디고 계속 실패하면 제한 시간에 중단합니다', async () => {
    request.mockRejectedValue(new TypeError('network error'))
    const result = reservationStream(url, headers, controller.signal)
    const failure = expect(result).rejects.toThrow('timed out')
    await jest.advanceTimersByTimeAsync(120_000)
    const attempts = request.mock.calls.length
    expect(attempts).toBeGreaterThan(1)
    await jest.runAllTimersAsync()
    await failure
    expect(request.mock.calls.length).toBeGreaterThan(attempts)
    expect(jest.getTimerCount()).toBe(0)
  })
})

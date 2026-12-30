const RESULT_TIMEOUT_MS = 180_000
const MAX_RETRY_DELAY_MS = 5_000

function waitForRetry(delay: number, signal: AbortSignal) {
  const { promise, resolve, reject } = Promise.withResolvers<void>()
  const timer = setTimeout(() => {
    signal.removeEventListener('abort', abort)
    resolve()
  }, delay)
  function abort() {
    clearTimeout(timer)
    reject(signal.reason)
  }
  signal.addEventListener('abort', abort, { once: true })
  return promise
}

function parseResult(block: string): boolean | undefined {
  const data = block
    .split(/\r?\n/)
    .filter(line => line === 'data' || line.startsWith('data:'))
    .map(line => line.slice(5).replace(/^ /, ''))
    .join('\n')

  if (data === 'true' || data === 'false') {
    return data === 'true'
  }
}

async function readResult(
  body: NonNullable<Response['body']>,
  signal: AbortSignal,
) {
  const reader = body
    .pipeThrough(new TextDecoderStream(), { signal })
    .getReader()
  let buffer = ''
  try {
    while (true) {
      const chunk = await reader.read().catch(() => undefined)
      if (!chunk || chunk.done) {
        // 연결이 끊기면 미완성 이벤트를 버리고 새 구독에서 다시 읽습니다.
        return
      }
      const blocks = (buffer + chunk.value).split(/\r?\n\r?\n/)
      buffer = blocks.pop()
      for (const block of blocks) {
        const result = parseResult(block)
        if (result !== undefined) {
          return result
        }
      }
    }
  } finally {
    reader.releaseLock()
  }
}

/** 예약을 다시 생성하지 않고 같은 예약의 결과만 재구독합니다. */
export async function reservationStream(
  url: string,
  headers: () => Record<string, string>,
  signal: AbortSignal,
): Promise<boolean> {
  const controller = new AbortController()
  const active = AbortSignal.any([signal, controller.signal])
  const timeout = setTimeout(
    () => controller.abort(new Error('Reservation stream timed out')),
    RESULT_TIMEOUT_MS,
  )
  let delay = 1_000
  try {
    while (true) {
      active.throwIfAborted()
      const response = await fetch(url, {
        method: 'GET',
        headers: { ...headers(), Accept: 'text/event-stream' },
        cache: 'no-store',
        signal: active,
      }).catch(() => undefined)

      if (response?.ok && response.body) {
        const result = await readResult(response.body, active)
        active.throwIfAborted()
        if (result !== undefined) {
          return result
        }
      } else if (response) {
        await response.body?.cancel()
        if (!response.ok && response.status < 500) {
          throw new Error(`HTTP ${response.status}`)
        }
      }

      active.throwIfAborted()
      await waitForRetry(delay, active)
      delay = Math.min(delay * 2, MAX_RETRY_DELAY_MS)
    }
  } finally {
    clearTimeout(timeout)
    controller.abort()
  }
}

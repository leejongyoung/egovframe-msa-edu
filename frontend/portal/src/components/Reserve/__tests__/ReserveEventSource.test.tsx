import type { IReserve } from '@service'
import { act, render } from '@testing-library/react'
import ReserveEventSource from '../ReserveEventSource'
import { reservationStream } from '../reservationStream'

jest.mock('@constants/env', () => ({ CLAIM_NAME: 'Authorization' }))
jest.mock('../reservationStream')

const subscribe = jest.mocked(reservationStream)

function reservation(reserveId: string) {
  return { reserveId, attachmentCode: `file-${reserveId}` } as IReserve
}

describe('ReserveEventSource', () => {
  const successCallback = jest.fn()
  const errorCallback = jest.fn()
  const callbacks = { successCallback, errorCallback }

  afterEach(() => jest.resetAllMocks())

  it('같은 예약을 다시 렌더링해도 성공 알림은 한 번만 보냅니다', async () => {
    subscribe.mockResolvedValue(true)
    const { rerender } = render(
      <ReserveEventSource data={reservation('1')} {...callbacks} />,
    )
    await act(async () => {
      rerender(<ReserveEventSource data={reservation('1')} {...callbacks} />)
    })
    expect(successCallback).toHaveBeenCalledTimes(1)
    expect(errorCallback).not.toHaveBeenCalled()
  })

  it('이전 예약의 늦은 결과를 무시하고 현재 예약의 실패만 한 번 처리합니다', async () => {
    const previous = Promise.withResolvers<boolean>()
    const current = Promise.withResolvers<boolean>()
    subscribe
      .mockReturnValueOnce(previous.promise)
      .mockReturnValueOnce(current.promise)

    const { rerender } = render(
      <ReserveEventSource data={reservation('1')} {...callbacks} />,
    )
    rerender(<ReserveEventSource data={reservation('2')} {...callbacks} />)
    await act(async () => {
      previous.resolve(true)
      current.resolve(false)
    })
    rerender(<ReserveEventSource data={reservation('2')} {...callbacks} />)

    expect(successCallback).not.toHaveBeenCalled()
    expect(errorCallback).toHaveBeenCalledTimes(1)
    expect(errorCallback).toHaveBeenCalledWith(expect.anything(), 'file-2')
  })

  it('재연결 실패로 결과를 알 수 없으면 첨부파일을 삭제하지 않습니다', async () => {
    subscribe.mockRejectedValueOnce(new Error('timed out'))
    await act(async () => {
      render(<ReserveEventSource data={reservation('3')} {...callbacks} />)
    })
    expect(errorCallback).toHaveBeenCalledTimes(1)
    expect(errorCallback).toHaveBeenCalledWith(expect.anything(), null)
    expect(successCallback).not.toHaveBeenCalled()
  })

  it('화면을 떠난 뒤에는 취소를 예약 오류로 알리지 않습니다', async () => {
    const pending = Promise.withResolvers<boolean>()
    subscribe.mockReturnValueOnce(pending.promise)
    const { unmount } = render(
      <ReserveEventSource data={reservation('4')} {...callbacks} />,
    )
    unmount()
    const signal = subscribe.mock.calls[0][2]
    expect(signal.aborted).toBe(true)
    await act(async () => pending.reject(signal.reason))
    expect(successCallback).not.toHaveBeenCalled()
    expect(errorCallback).not.toHaveBeenCalled()
  })
})

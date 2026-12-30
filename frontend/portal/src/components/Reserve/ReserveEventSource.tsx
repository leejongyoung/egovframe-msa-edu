import { CLAIM_NAME } from '@constants/env'
import { IReserve } from '@service'
import axios from 'axios'
import React, { useEffect, useEffectEvent, useState } from 'react'
import { reservationStream } from './reservationStream'

interface ReserveEventSourceProps {
  data: IReserve
  successCallback: () => void
  errorCallback: (error: any, attachmentCode: string) => void
}

const ReserveEventSource = ({
  data,
  successCallback,
  errorCallback,
}: ReserveEventSourceProps) => {
  const [isSuccess, setSuccess] = useState<string>(null)
  const reserveId = data?.reserveId

  const report = useEffectEvent((result?: boolean) => {
    if (result === undefined) {
      // 결과가 확인되지 않은 예약의 첨부파일은 유지합니다.
      errorCallback(
        {
          message:
            '예약 결과를 확인하지 못했습니다. 예약 내역을 확인해 주세요.',
        },
        null,
      )
      return
    }

    setSuccess(String(result))
    if (result) {
      successCallback()
    } else {
      errorCallback({ message: '예약에 실패했습니다.' }, data.attachmentCode)
    }
  })

  useEffect(() => {
    if (reserveId == null) {
      return
    }

    const controller = new AbortController()
    const { signal } = controller
    const finish = (result?: boolean) => {
      if (!signal.aborted) {
        report(result)
      }
    }

    reservationStream(
      `/api/reserve-event/${encodeURIComponent(reserveId)}`,
      () => ({
        [CLAIM_NAME]: String(axios.defaults.headers.common[CLAIM_NAME] ?? ''),
      }),
      signal,
    ).then(finish, () => finish())

    return () => controller.abort()
  }, [reserveId])

  return <>{isSuccess}</>
}

export default ReserveEventSource

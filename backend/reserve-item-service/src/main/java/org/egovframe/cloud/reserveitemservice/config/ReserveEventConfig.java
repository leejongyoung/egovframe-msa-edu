package org.egovframe.cloud.reserveitemservice.config;


import java.util.function.Consumer;

import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveSaveRequestDto;
import org.egovframe.cloud.reserveitemservice.service.reserveItem.ReserveItemService;
import org.springframework.cloud.stream.function.StreamBridge;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.messaging.support.MessageBuilder;

import lombok.RequiredArgsConstructor;

/**
 * org.egovframe.cloud.reserverequestservice.config.ReserveEventConfig
 *
 * event stream 설정 class
 *
 * @author 표준프레임워크센터 shinmj
 * @version 1.0
 * @since 2021/09/16
 *
 * <pre>
 * << 개정이력(Modification Information) >>
 *
 *     수정일        수정자           수정내용
 *  ----------    --------    ---------------------------
 *  2021/09/16    shinmj       최초 생성
 *  2026/06/26    이백행          [2026년 컨트리뷰션] @Bean 메서드의 불필요한 public 접근제어자 제거
 * </pre>
 */
@RequiredArgsConstructor
@Configuration
public class ReserveEventConfig {

    private final ReserveItemService reserveItemService;
    private final StreamBridge streamBridge;

    /**
     * 예약 신청 후 재고 변경에 대한 consumer
     *
     * @return
     */
    @Bean
    Consumer<ReserveSaveRequestDto> reserveRequest() {
        return request -> {
            // RabbitMQ 리스너가 트랜잭션 완료 전에 메시지를 확인 처리하지 않도록 기다립니다.
            String reserveId = request.getReserveId();
            Boolean updated = reserveItemService.reserveInventory(reserveId, request.getReserveItemId(), request.getReserveQty())
                    .block();
            publishResult(reserveId, updated);
        };
    }

    private void publishResult(String reserveId, Boolean updated) {
        RequestMessage result = RequestMessage.builder().reserveId(reserveId).isItemUpdated(updated).build();
        if (!streamBridge.send("inventoryUpdated-out-0", MessageBuilder.withPayload(result)
                .setHeader("reserveUUID", reserveId).build())) {
            throw new IllegalStateException("Inventory result was not accepted");
        }
    }

}

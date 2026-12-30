package org.egovframe.cloud.reserveitemservice.service.reserveItem;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Duration;
import java.time.LocalDateTime;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

import org.egovframe.cloud.reserveitemservice.config.R2dbcConfig;
import org.egovframe.cloud.reserveitemservice.domain.reserveItem.ReserveItem;
import org.egovframe.cloud.reserveitemservice.domain.reserveItem.ReserveItemRepository;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.cloud.stream.function.StreamBridge;
import org.springframework.context.annotation.Import;
import org.springframework.r2dbc.core.DatabaseClient;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.ReactiveTransactionManager;
import org.springframework.transaction.reactive.TransactionalOperator;

import reactor.core.publisher.Mono;
import reactor.core.publisher.Sinks;
import reactor.core.scheduler.Schedulers;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@ActiveProfiles("test")
@Import(R2dbcConfig.class)
class InventoryContentionTest {

    @Autowired ReserveItemService service;
    @Autowired ReserveItemRepository items;
    @Autowired DatabaseClient database;
    @Autowired ReactiveTransactionManager transactions;
    @MockitoBean StreamBridge streamBridge;

    private final String reserveId = UUID.randomUUID().toString();
    private Long id;

    private void stock(int quantity) {
        LocalDateTime now = LocalDateTime.now();
        id = items.save(ReserveItem.builder().reserveItemName("test").categoryId("education")
                .requestStartDate(now.minusDays(1)).requestEndDate(now.plusDays(1))
                .totalQty(quantity).inventoryQty(quantity).build()).block().getReserveItemId();
    }

    @AfterEach
    void cleanUp() {
        database.sql("DELETE FROM reserve_inventory_result WHERE reserve_id = :id")
                .bind("id", reserveId).then().block();
        items.deleteById(id).block();
    }

    @Test
    void onlyOneTransactionCanTakeTheLastItem() throws Exception {
        stock(1);
        assertThat(compete(service.updateInventory(id, 1), service.updateInventory(id, 1), true)).isFalse();
        assertThat(items.findById(id).block().getInventoryQty()).isZero();
    }

    @Test
    void concurrentRedeliveryReturnsSuccessWithoutAnotherDebit() throws Exception {
        stock(4);
        assertThat(compete(service.reserveInventory(reserveId, id, 2),
                service.reserveInventory(reserveId, id, 2), true)).isTrue();
        assertThat(items.findById(id).block().getInventoryQty()).isEqualTo(2);
    }

    @Test
    void concurrentMissingItemRequestsShareTheRejection() throws Exception {
        stock(1);
        items.deleteById(id).block();
        assertThat(compete(service.reserveInventory(reserveId, id, 1),
                service.reserveInventory(reserveId, id, 1), false)).isFalse();
        assertThatThrownBy(() -> service.reserveInventory(reserveId, id, 2).block())
                .isInstanceOf(IllegalStateException.class);
    }

    @Test
    void acceptedReservationStaysAcceptedAfterInventoryRunsOut() {
        stock(3);
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isTrue();
        assertThat(service.updateInventory(id, 1).block()).isTrue();
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isTrue();
        assertThat(items.findById(id).block().getInventoryQty()).isZero();
    }

    @Test
    void rejectedReservationStaysRejectedAfterRestocking() {
        stock(1);
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isFalse();
        database.sql("UPDATE reserve_item SET total_qty = 3, inventory_qty = 3 WHERE reserve_item_id = :id")
                .bind("id", id).then().block();
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isFalse();
        assertThat(items.findById(id).block().getInventoryQty()).isEqualTo(3);
    }

    @Test
    void reservationIdCannotBeReusedForAnotherQuantityOrItem() {
        stock(5);
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isTrue();
        assertThatThrownBy(() -> service.reserveInventory(reserveId, id, 1).block())
                .isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(() -> service.reserveInventory(reserveId, -1L, 2).block())
                .isInstanceOf(IllegalStateException.class);
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isTrue();
        assertThat(items.findById(id).block().getInventoryQty()).isEqualTo(3);
    }

    @Test
    void rollbackDiscardsBothResultAndDebit() {
        stock(2);
        Boolean accepted = TransactionalOperator.create(transactions)
                .execute(tx -> service.reserveInventory(reserveId, id, 2).doOnNext(result -> tx.setRollbackOnly()))
                .single().block();
        assertThat(accepted).isTrue();
        assertThat(items.findById(id).block().getInventoryQty()).isEqualTo(2);
        assertThat(service.reserveInventory(reserveId, id, 2).block()).isTrue();
        assertThat(items.findById(id).block().getInventoryQty()).isZero();
    }

    private boolean compete(Mono<Boolean> initial, Mono<Boolean> concurrent, boolean expectedFirst) throws Exception {
        Sinks.One<Void> release = Sinks.one();
        Sinks.One<Boolean> decided = Sinks.one();
        var first = TransactionalOperator.create(transactions).transactional(
                initial.flatMap(result -> {
                    decided.tryEmitValue(result);
                    return release.asMono().thenReturn(result);
                })).subscribeOn(Schedulers.boundedElastic()).toFuture();
        try {
            assertThat(decided.asMono().block(Duration.ofSeconds(5))).isEqualTo(expectedFirst);
            var second = concurrent.subscribeOn(Schedulers.boundedElastic()).toFuture();
            // 재고 행 잠금 또는 같은 예약 ID의 삽입을 기다릴 때까지 첫 번째 커밋을 보류합니다.
            database.sql("""
                    SELECT COUNT(*) FROM INFORMATION_SCHEMA.SESSIONS
                    WHERE BLOCKER_ID IS NOT NULL OR UPPER(EXECUTING_STATEMENT) LIKE 'INSERT INTO RESERVE_INVENTORY_RESULT%'
                    """)
                    .map((row, metadata) -> row.get(0, Long.class)).one()
                    .filter(count -> count > 0)
                    .repeatWhenEmpty(repeat -> repeat.delayElements(Duration.ofMillis(10)))
                    .block(Duration.ofSeconds(3));
            release.tryEmitEmpty();
            assertThat(first.get(5, TimeUnit.SECONDS)).isEqualTo(expectedFirst);
            return second.get(5, TimeUnit.SECONDS);
        } finally {
            release.tryEmitEmpty();
        }
    }
}

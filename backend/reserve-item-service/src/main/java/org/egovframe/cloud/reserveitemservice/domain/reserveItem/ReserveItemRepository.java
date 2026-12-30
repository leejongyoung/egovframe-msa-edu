package org.egovframe.cloud.reserveitemservice.domain.reserveItem;

import org.springframework.data.r2dbc.repository.Modifying;
import org.springframework.data.r2dbc.repository.Query;
import org.springframework.data.r2dbc.repository.R2dbcRepository;
import org.springframework.data.repository.query.Param;

import reactor.core.publisher.Mono;

/**
 * org.egovframe.cloud.reserveitemservice.domain.reserveItem.ReserveItemRepository
 *
 * 예약 물품 도메인 repository interface
 *
 * @author 표준프레임워크센터 shinmj
 * @version 1.0
 * @since 2021/09/09
 *
 * <pre>
 * << 개정이력(Modification Information) >>
 *
 *     수정일        수정자           수정내용
 *  ----------    --------    ---------------------------
 *  2021/09/09    shinmj       최초 생성
 * </pre>
 */
public interface ReserveItemRepository extends R2dbcRepository<ReserveItem, Long>, ReserveItemRepositoryCustom {

    @Query("SELECT * FROM reserve_item WHERE reserve_item_id = :id FOR UPDATE")
    Mono<ReserveItem> findForInventoryUpdate(@Param("id") Long id);

    record InventoryResult(Long reserveItemId, Integer reserveQty, boolean accepted) {
        public boolean replay(Long itemId, Integer qty) {
            if (!reserveItemId.equals(itemId) || !reserveQty.equals(qty)) {
                throw new IllegalStateException("Reservation ID reused for a different inventory request");
            }
            return accepted;
        }
    }

    @Query("""
            SELECT reserve_item_id, reserve_qty, accepted FROM reserve_inventory_result
            WHERE reserve_id = :reserveId FOR UPDATE
            """)
    Mono<InventoryResult> findInventoryResult(@Param("reserveId") String reserveId);

    @Modifying
    @Query("""
            INSERT INTO reserve_inventory_result (reserve_id, reserve_item_id, reserve_qty, accepted)
            VALUES (:reserveId, :itemId, :qty, :accepted)
            """)
    Mono<Void> insertInventoryResult(@Param("reserveId") String reserveId, @Param("itemId") Long itemId,
                                     @Param("qty") Integer qty, @Param("accepted") boolean accepted);

}

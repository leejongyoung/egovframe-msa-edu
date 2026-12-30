package org.egovframe.cloud.reserverequestservice.domain;

import org.springframework.data.r2dbc.repository.Modifying;
import org.springframework.data.r2dbc.repository.Query;
import org.springframework.data.r2dbc.repository.R2dbcRepository;
import org.springframework.data.repository.query.Param;

import reactor.core.publisher.Mono;

/**
 * org.egovframe.cloud.reserverequestservice.domain.Reserve
 *
 * 예약 도메인 repository interface
 *
 * @author 표준프레임워크센터 shinmj
 * @version 1.0
 * @since 2021/09/15
 *
 * <pre>
 * << 개정이력(Modification Information) >>
 *
 *     수정일        수정자           수정내용
 *  ----------    --------    ---------------------------
 *  2021/09/15    shinmj       최초 생성
 * </pre>
 */
public interface ReserveRepository extends R2dbcRepository<Reserve, String>, ReserveRepositoryCustom {

    @Query("SELECT * FROM reserve WHERE reserve_id = :id AND reserve_status_id = 'request' FOR UPDATE")
    Mono<Reserve> lockPending(@Param("id") String id);

    @Modifying
    @Query("INSERT INTO reserve_stream_result (reserve_id, user_id, accepted) VALUES (:id, :owner, :accepted)")
    Mono<Void> storeResult(@Param("id") String id, @Param("owner") String owner, @Param("accepted") boolean accepted);

    // 승인과 거절 모두 원래 신청자에게만 결과를 재전송합니다. 거절된 신청 행은 삭제됩니다.
    @Query("""
            SELECT CASE WHEN accepted THEN 'true' ELSE 'false' END AS decision
              FROM reserve_stream_result WHERE reserve_id = :id AND user_id = :owner
            UNION ALL
            SELECT 'pending' FROM reserve
             WHERE reserve_id = :id AND user_id = :owner AND reserve_status_id = 'request'
            """)
    Mono<String> streamState(@Param("id") String id, @Param("owner") String owner);
}

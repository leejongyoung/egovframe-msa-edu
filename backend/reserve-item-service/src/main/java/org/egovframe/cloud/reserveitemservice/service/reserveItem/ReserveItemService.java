package org.egovframe.cloud.reserveitemservice.service.reserveItem;

import java.util.Collection;
import java.util.Map;
import java.util.Optional;

import org.egovframe.cloud.reactive.service.ReactiveAbstractService;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemListResponseDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemMainResponseDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemRelationResponseDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemRequestDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemResponseDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemSaveRequestDto;
import org.egovframe.cloud.reserveitemservice.api.reserveItem.dto.ReserveItemUpdateRequestDto;
import org.egovframe.cloud.reserveitemservice.domain.reserveItem.ReserveItem;
import org.egovframe.cloud.reserveitemservice.domain.reserveItem.ReserveItemRepository;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageImpl;
import org.springframework.data.domain.Pageable;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import lombok.RequiredArgsConstructor;
import reactor.core.publisher.Mono;

/**
 * org.egovframe.cloud.reserveitemservice.service.reserveItem.ReserveItemService
 *
 * 예약 물품 service class
 *
 * @author 표준프레임워크센터 shinmj
 * @version 1.0
 * @since 2021/09/13
 *
 * <pre>
 * << 개정이력(Modification Information) >>
 *
 *     수정일        수정자           수정내용
 *  ----------    --------    ---------------------------
 *  2021/09/13    shinmj       최초 생성
 * </pre>
 */
@RequiredArgsConstructor
@Transactional
@Service
public class ReserveItemService extends ReactiveAbstractService {

    private static final String RESERVE_CATEGORY_CODE = "reserve-category";
    private static final String RESERVE_CATEGORY_CODE_ALL = "all";

    private final ReserveItemRepository reserveItemRepository;


    /**
     * 목록 조회
     *
     * @param requestDto
     * @param pageable
     * @return
     */
    @Transactional(readOnly = true)
    public Mono<Page<ReserveItemListResponseDto>> search(ReserveItemRequestDto requestDto, Pageable pageable) {
        return reserveItemRepository.search(requestDto, pageable)
                .flatMap(this::convertReserveItemListResponseDto)
                .collectList()
                .zipWith(reserveItemRepository.searchCount(requestDto, pageable))
                .flatMap(tuple -> Mono.just(new PageImpl<>(tuple.getT1(), pageable, tuple.getT2())));
    }

    /**
     * 목록 조회 - 사용자가 조회 시
     *
     * @param categoryId
     * @param requestDto
     * @param pageable
     * @return
     */
    @Transactional(readOnly = true)
    public Mono<Page<ReserveItemListResponseDto>> searchForUser(String categoryId, ReserveItemRequestDto requestDto, Pageable pageable) {
        if (!RESERVE_CATEGORY_CODE_ALL.equals(categoryId)) {
            requestDto.setCategoryId(categoryId);
        }
        return reserveItemRepository.search(requestDto, pageable)
                .flatMap(this::convertReserveItemListResponseDto)
                .collectList()
                .zipWith(reserveItemRepository.searchCount(requestDto, pageable))
                .flatMap(tuple -> Mono.just(new PageImpl<>(tuple.getT1(), pageable, tuple.getT2())));
    }

    /**
     * 한건 조회
     *
     * @param reserveItemId
     * @return
     */
    @Transactional(readOnly = true)
    public Mono<ReserveItemResponseDto> findById(Long reserveItemId) {
        return reserveItemRepository.findById(reserveItemId)
                .switchIfEmpty(monoResponseStatusEntityNotFoundException(reserveItemId))
                .flatMap(this::convertReserveItemResponseDto);
    }

    /**
     * 저장
     *
     * @param saveRequestDto
     * @return
     */
    public Mono<ReserveItemResponseDto> save(ReserveItemSaveRequestDto saveRequestDto) {
        return reserveItemRepository.save(saveRequestDto.toEntity())
                .flatMap(this::convertReserveItemResponseDto);
    }

    /**
     * 수정
     *
     * @param id
     * @param updateRequestDto
     * @return
     */
    public Mono<Void> update(Long id, ReserveItemUpdateRequestDto updateRequestDto) {
        return reserveItemRepository.findById(id)
                .switchIfEmpty(monoResponseStatusEntityNotFoundException(id))
                .map(reserveItem -> reserveItem.update(updateRequestDto))
                .flatMap(reserveItemRepository::save)
                .then();
    }

    /**
     * 사용여부 업데이트
     *
     * @param reserveItemId
     * @param isUse
     * @return
     */
    public Mono<Void> updateIsUse(Long reserveItemId, Boolean isUse) {
        return reserveItemRepository.findById(reserveItemId)
                .switchIfEmpty(monoResponseStatusEntityNotFoundException(reserveItemId))
                .map(reserveItem -> reserveItem.updateIsUse(isUse))
                .flatMap(reserveItemRepository::save)
                .then();
    }

    /**
     * 예약 신청(관리자) 시 재고 변경
     *
     * @param reserveItemId
     * @param reserveQty
     * @return
     */
    public Mono<Boolean> updateInventory(Long reserveItemId, Integer reserveQty) {
        return reserveItemRepository.findForInventoryUpdate(reserveItemId)
                .switchIfEmpty(monoResponseStatusEntityNotFoundException(reserveItemId))
                .flatMap(reserveItem -> {
                    int qty = reserveItem.getInventoryQty() - reserveQty;
                    if (qty < 0) {
                        return Mono.just(false);
                    }
                    return reserveItemRepository.save(reserveItem.updateInventoryQty(reserveQty)).thenReturn(true);
                });
    }

    /**
     * 물품 잠금을 얻은 뒤 최신 처리 결과를 확인합니다. 재전송 시에는 현재 재고와 무관하게 최초 결과를 반환합니다.
     */
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public Mono<Boolean> reserveInventory(String reserveId, Long reserveItemId, Integer reserveQty) {
        return reserveItemRepository.findForInventoryUpdate(reserveItemId)
                .singleOptional()
                .flatMap(item -> replayInventory(reserveId, reserveItemId, reserveQty)
                        .switchIfEmpty(Mono.defer(() -> reserveOnce(reserveId, reserveItemId, reserveQty, item))));
    }

    private Mono<Boolean> replayInventory(String reserveId, Long itemId, Integer qty) {
        return reserveItemRepository.findInventoryResult(reserveId)
                .map(result -> result.replay(itemId, qty));
    }

    private Mono<Boolean> reserveOnce(String reserveId, Long itemId, Integer qty, Optional<ReserveItem> item) {
        if (item.isEmpty() || !"valid".equals(item.get().validate(qty))) {
            // 물품이 없으면 잠글 행도 없으므로 동시에 기록된 결과를 기본 키로 다시 확인합니다.
            return reserveItemRepository.insertInventoryResult(reserveId, itemId, qty, false).thenReturn(false)
                    .onErrorResume(DuplicateKeyException.class, conflict ->
                            replayInventory(reserveId, itemId, qty).switchIfEmpty(Mono.error(conflict)));
        }
        return reserveItemRepository.insertInventoryResult(reserveId, itemId, qty, true)
                .then(reserveItemRepository.save(item.get().updateInventoryQty(qty)))
                .thenReturn(true);
    }

    /**
     * 한건 조회 - 연관된 데이터도 같이 조회 (e.g. codename, location)
     *
     * @param reserveItemId
     * @return
     */
    public Mono<ReserveItemRelationResponseDto> findByIdWithRelations(Long reserveItemId) {
        return reserveItemRepository.findWithRelation(reserveItemId)
                .switchIfEmpty(monoResponseStatusEntityNotFoundException(reserveItemId))
                .flatMap(reserveItem ->
                        Mono.just(ReserveItemRelationResponseDto.builder().entity(reserveItem).build()));
    }

    /**
     * 각 카테고리별 최신 예약 물품 조회
     * 파라미터로 받는 개수만큼 조회한다.
     *
     * @param count 조회할 개수 0:전체
     * @return
     */
    public Mono<Map<String, Collection<ReserveItemMainResponseDto>>> findLatest(Integer count) {
        return reserveItemRepository.findCodeDetail(RESERVE_CATEGORY_CODE)
            .flatMap(code -> reserveItemRepository.findLatestByCategory(count, code.getCodeId()))
            .map(reserveItem -> ReserveItemMainResponseDto.builder().entity(reserveItem).build())
            .collectMultimap(ReserveItemMainResponseDto::getCategoryName);

    }


    /**
     * entity -> dto 변환
     *
     * @param reserveItem
     * @return
     */
    private Mono<ReserveItemResponseDto> convertReserveItemResponseDto(ReserveItem reserveItem) {
        return Mono.just(ReserveItemResponseDto.builder().reserveItem(reserveItem).build());
    }

    /**
     * entity -> dto 변환
     *
     * @param reserveItem
     * @return
     */
    private Mono<ReserveItemListResponseDto> convertReserveItemListResponseDto(ReserveItem reserveItem) {
        return Mono.just(ReserveItemListResponseDto.builder().entity(reserveItem).build());
    }

}

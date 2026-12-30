package org.egovframe.cloud.reservechecksevice.client;

import java.util.List;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.web.filter.reactive.ServerWebExchangeContextFilter;

import reactivefeign.client.ReactiveHttpRequestInterceptor;
import reactor.core.publisher.Mono;

@Configuration(proxyBeanMethods = false)
class ReservationReadClientConfig {

    @Bean
    ServerWebExchangeContextFilter reservationExchangeContext() {
        return new ServerWebExchangeContextFilter();
    }

    // 예약 상세의 내부 조회에만 현재 요청의 인증 정보를 전달합니다.
    @Bean
    ReactiveHttpRequestInterceptor reservationReadAuthorization() {
        return request -> Mono.deferContextual(context -> {
            Class<?> client = request.target().type();
            if (HttpMethod.GET.matches(request.method())
                    && (client == ReserveItemServiceClient.class || client == UserServiceClient.class)) {
                ServerWebExchangeContextFilter.getExchange(context)
                        .map(exchange -> exchange.getRequest().getHeaders().getFirst(HttpHeaders.AUTHORIZATION))
                        .ifPresent(value -> request.headers().putIfAbsent(HttpHeaders.AUTHORIZATION, List.of(value)));
            }
            return Mono.just(request);
        });
    }
}

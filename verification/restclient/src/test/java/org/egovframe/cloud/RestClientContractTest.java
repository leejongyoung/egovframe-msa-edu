package org.egovframe.cloud;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.function.Function;

import org.egovframe.cloud.boardservice.config.LoadBalancedRestClientConfig;
import org.egovframe.cloud.boardservice.service.role.DelegatingAuthorizationService;
import org.egovframe.cloud.userservice.api.user.dto.SocialUserResponseDto;
import org.egovframe.cloud.userservice.config.RestClientConfig;
import org.egovframe.cloud.userservice.service.user.SocialUserClient;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.test.context.support.TestPropertySourceUtils;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.HttpServerErrorException;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

class RestClientContractTest {

    @EnableAutoConfiguration
    static class LoadBalancerApplication {
    }

    private record Response(int status, String body) {
    }

    private record Request(String method, String uri, String authorization, String contentType, String accept, int size) {
    }

    private final Queue<Response> responses = new ConcurrentLinkedQueue<>();
    private final Queue<Request> requests = new ConcurrentLinkedQueue<>();
    private final AnnotationConfigApplicationContext context = new AnnotationConfigApplicationContext();
    private HttpServer server;

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", this::handle);
        server.start();
        String url = "http://127.0.0.1:" + server.getAddress().getPort();
        TestPropertySourceUtils.addInlinedPropertiesToEnvironment(context,
                "spring.cloud.discovery.client.simple.instances.user-service[0].uri=" + url,
                "spring.security.oauth2.client.provider.naver.user-info-uri=" + url + "/v1/nid/me",
                "spring.security.oauth2.client.provider.kakao.user-info-uri=" + url + "/v2/user/me");
    }

    private void handle(HttpExchange exchange) throws IOException {
        try (exchange) {
            var headers = exchange.getRequestHeaders();
            requests.add(new Request(exchange.getRequestMethod(), exchange.getRequestURI().toString(),
                    headers.getFirst("Authorization"), headers.getFirst("Content-Type"), headers.getFirst("Accept"),
                    exchange.getRequestBody().readAllBytes().length));
            Response response = responses.remove();
            byte[] body = response.body().getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(response.status(), body.length == 0 ? -1 : body.length);
            exchange.getResponseBody().write(body);
        }
    }

    @AfterEach
    void close() {
        context.close();
        server.stop(0);
    }

    @Test
    void boardUsesDiscoveryForAuthorization() {
        context.register(LoadBalancerApplication.class, LoadBalancedRestClientConfig.class, DelegatingAuthorizationService.class);
        context.refresh();
        var service = context.getBean("authorizationService", DelegatingAuthorizationService.class);
        assertAuthorization("/board-service", request -> service.isAuthorization(request, null));
    }

    @Test
    void portalUsesDiscoveryForAuthorization() {
        context.register(LoadBalancerApplication.class,
                org.egovframe.cloud.portalservice.config.LoadBalancedRestClientConfig.class,
                org.egovframe.cloud.portalservice.service.role.DelegatingAuthorizationService.class);
        context.refresh();
        var service = context.getBean("authorizationService",
                org.egovframe.cloud.portalservice.service.role.DelegatingAuthorizationService.class);
        assertAuthorization("/portal-service", request -> service.isAuthorization(request, null));
    }

    private void assertAuthorization(String prefix, Function<MockHttpServletRequest, Boolean> check) {
        var request = new MockHttpServletRequest("PATCH", "/api/v1/items/%ED%95%9C%2F1");
        request.setQueryString("page=3");
        request.addHeader("Authorization", "Bearer example");
        responses.add(new Response(200, "true"));
        assertTrue(check.apply(request));
        assertEquals(new Request("GET", "/api/v1/authorizations/check?httpMethod=PATCH&requestPath="
                + prefix + "/api/v1/items/%25ED%2595%259C%252F1", "Bearer example", null,
                "application/json, application/*+json", 0), requests.remove());

        request.removeHeader("Authorization");
        responses.add(new Response(200, "false"));
        assertFalse(check.apply(request));
        assertNull(requests.remove().authorization());
        request.addHeader("Authorization", "  ");
        responses.add(new Response(204, ""));
        assertFalse(check.apply(request));
        assertNull(requests.remove().authorization());

        responses.add(new Response(403, "{\"status\":403}"));
        var denied = assertThrows(HttpClientErrorException.Forbidden.class, () -> check.apply(request));
        assertEquals("{\"status\":403}", denied.getResponseBodyAsString());
        responses.add(new Response(502, "{\"status\":502}"));
        var unavailable = assertThrows(HttpServerErrorException.BadGateway.class, () -> check.apply(request));
        assertEquals("{\"status\":502}", unavailable.getResponseBodyAsString());
    }

    private SocialUserClient socialClient() {
        context.register(RestClientConfig.class, SocialUserClient.class);
        context.refresh();
        return context.getBean(SocialUserClient.class);
    }

    @Test
    void naverUsesProviderHeadersAndNestedResponse() {
        var client = socialClient();
        responses.add(new Response(200, """
                {"resultcode":"00","response":{"id":"n1","email":"n@example.org","name":"홍길동"}}
                """));
        SocialUserResponseDto user = client.getNaverUserInfo("example");
        assertProviderRequest("/v1/nid/me");
        assertEquals("n1", user.getId());
        assertEquals("n@example.org", user.getEmail());
        assertEquals("홍길동", user.getName());
        responses.add(new Response(200, "{\"resultcode\":\"01\",\"response\":{\"id\":\"n2\"}}"));
        assertNull(client.getNaverUserInfo("example"));
    }

    @Test
    void kakaoUsesProviderHeadersAndOptionalProfile() {
        var client = socialClient();
        responses.add(new Response(200, """
                {"id":42,"kakao_account":{"email":"k@example.org","profile":{"nickname":"테스트"}}}
                """));
        SocialUserResponseDto user = client.getKakaoUserInfo("example");
        assertProviderRequest("/v2/user/me");
        assertEquals("42", user.getId());
        assertEquals("k@example.org", user.getEmail());
        assertEquals("테스트", user.getName());
        responses.add(new Response(200, "{\"id\":43,\"kakao_account\":{\"email\":\"\"}}"));
        SocialUserResponseDto partial = client.getKakaoUserInfo("example");
        assertNull(partial.getName());
        assertNull(partial.getEmail());
    }

    private void assertProviderRequest(String path) {
        assertEquals(new Request("GET", path, "Bearer example", "application/x-www-form-urlencoded",
                "text/plain, application/json, application/*+json, */*", 0), requests.remove());
    }

    @Test
    void emptyProviderBodiesAreDistinctFromHttpErrors() {
        var client = socialClient();
        responses.add(new Response(204, ""));
        assertNull(client.getNaverUserInfo("example"));
        responses.add(new Response(200, ""));
        assertNull(client.getKakaoUserInfo("example"));
        responses.add(new Response(401, "{\"error\":\"인증 실패\"}"));
        var denied = assertThrows(HttpClientErrorException.Unauthorized.class, () -> client.getNaverUserInfo("example"));
        assertEquals("{\"error\":\"인증 실패\"}", denied.getResponseBodyAsString());
        responses.add(new Response(503, "{\"status\":503}"));
        var unavailable = assertThrows(HttpServerErrorException.ServiceUnavailable.class,
                () -> client.getKakaoUserInfo("example"));
        assertEquals("{\"status\":503}", unavailable.getResponseBodyAsString());
    }
}

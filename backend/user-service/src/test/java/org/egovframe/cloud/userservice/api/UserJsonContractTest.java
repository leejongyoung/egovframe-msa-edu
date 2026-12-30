package org.egovframe.cloud.userservice.api;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.Map;

import org.egovframe.cloud.userservice.support.TestTokens;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.resttestclient.TestRestTemplate;
import org.springframework.boot.resttestclient.autoconfigure.AutoConfigureTestRestTemplate;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.jdbc.Sql;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.BooleanNode;

@AutoConfigureTestRestTemplate
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = "springdoc.default-produces-media-type=application/json")
@ActiveProfiles("test")
@DirtiesContext
class UserJsonContractTest {

    private static final String CHECK = "/api/v1/authorizations/check";
    private static final String SOCIAL = "/api/v1/users/social";
    private static HttpServer providers;

    @Autowired
    private TestRestTemplate http;

    // 외부 제공자만 루프백으로 대체하고 컨트롤러부터 RestClient까지 실제 HTTP로 호출합니다.
    @DynamicPropertySource
    static void providerEndpoints(DynamicPropertyRegistry registry) throws IOException {
        providers = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        providers.createContext("/v1/nid/me", exchange -> {
            if ("Bearer rejected".equals(exchange.getRequestHeaders().getFirst(HttpHeaders.AUTHORIZATION))) {
                respond(exchange, "rejected", "{\"resultcode\":\"024\"}");
            } else {
                respond(exchange, "naver-test", """
                        {"resultcode":"00","response":{"id":"00123","name":"김하늘","email":"sky@example.test"}}
                        """);
            }
        });
        providers.createContext("/v2/user/me", exchange -> respond(exchange, "kakao-test", """
                {"id":9007199254740993,"kakao_account":{"profile":{"nickname":"별빛"}}}
                """));
        providers.start();
        String base = "http://127.0.0.1:" + providers.getAddress().getPort();
        String prefix = "spring.security.oauth2.client.provider.";
        registry.add(prefix + "naver.user-info-uri", () -> base + "/v1/nid/me");
        registry.add(prefix + "kakao.user-info-uri", () -> base + "/v2/user/me");
    }

    private static void respond(HttpExchange exchange, String token, String json) throws IOException {
        try (exchange) {
            var headers = exchange.getRequestHeaders();
            if (!"GET".equals(exchange.getRequestMethod())
                    || !exchange.getHttpContext().getPath().equals(exchange.getRequestURI().toString())
                    || !("Bearer " + token).equals(headers.getFirst(HttpHeaders.AUTHORIZATION))
                    || !MediaType.APPLICATION_FORM_URLENCODED_VALUE.equals(headers.getFirst(HttpHeaders.CONTENT_TYPE))
                    || !headers.getFirst(HttpHeaders.ACCEPT).contains(MediaType.APPLICATION_JSON_VALUE)) {
                exchange.sendResponseHeaders(400, -1);
                return;
            }
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().set(HttpHeaders.CONTENT_TYPE, MediaType.APPLICATION_JSON_VALUE);
            exchange.sendResponseHeaders(200, body.length);
            exchange.getResponseBody().write(body);
        }
    }

    @AfterAll
    static void stopProviders() {
        providers.stop(0);
    }

    @Test
    void groupedDocumentDescribesAuthorizationAndSocialConsumers() {
        ResponseEntity<JsonNode> response = http.getForEntity("/v3/api-docs/user-service", JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        assertThat(response.getHeaders().getContentType().isCompatibleWith(MediaType.APPLICATION_JSON)).isTrue();
        JsonNode doc = response.getBody();
        JsonNode check = doc.path("paths").path(CHECK).path("get");
        assertThat(check.path("parameters").values()).extracting(p -> p.path("name").stringValue())
                .containsExactlyInAnyOrder("httpMethod", "requestPath");
        for (JsonNode parameter : check.path("parameters")) {
            assertThat(parameter.path("in").stringValue()).isEqualTo("query");
            assertThat(parameter.path("required")).isEqualTo(BooleanNode.TRUE);
            assertThat(parameter.at("/schema/type").stringValue()).isEqualTo("string");
        }
        assertThat(check.at("/responses/200/content/application~1json/schema/type").stringValue()).isEqualTo("boolean");
        JsonNode post = doc.path("paths").path(SOCIAL).path("post");
        assertThat(post.at("/requestBody/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/SocialUserRequestDto");
        assertThat(post.at("/responses/200/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/SocialUserResponseDto");
        JsonNode schemas = doc.at("/components/schemas");
        assertThat(schemas.at("/SocialUserRequestDto/properties/provider/type").stringValue()).isEqualTo("string");
        assertThat(schemas.at("/SocialUserRequestDto/properties/token/type").stringValue()).isEqualTo("string");
        assertThat(schemas.at("/SocialUserResponseDto/properties/id/type").stringValue()).isEqualTo("string");
    }

    @Test
    @Sql(statements = {"""
            insert into authorization (authorization_name, url_pattern_value, http_method_code, sort_seq, created_by, created_date)
            values ('게시판 등록', '/board-service/api/v1/boards', 'POST', 901, 'contract', now()),
                   ('코드 조회', '/portal-service/api/v1/codes/?*', 'GET', 902, 'contract', now());
            """, """
            insert into role_authorization (role_id, authorization_no, created_by, created_date)
            select 'ROLE_ADMIN', authorization_no, 'contract', now() from authorization where sort_seq in (901, 902);
            """})
    void checkReturnsBareJsonBooleansForBoardAndPortalPaths() {
        assertThat(check("POST", "/board-service/api/v1/boards")).isEqualTo(BooleanNode.TRUE);
        assertThat(check("GET", "/portal-service/api/v1/codes/JSON_CONTRACT")).isEqualTo(BooleanNode.TRUE);
        assertThat(check("DELETE", "/portal-service/api/v1/codes/JSON_CONTRACT")).isEqualTo(BooleanNode.FALSE);
    }

    private JsonNode check(String method, String path) {
        HttpHeaders headers = new HttpHeaders();
        headers.set(HttpHeaders.AUTHORIZATION, TestTokens.bearer("contract", TestTokens.ADMIN));
        ResponseEntity<JsonNode> result = http.exchange(CHECK + "?httpMethod={method}&requestPath={path}",
                HttpMethod.GET, new HttpEntity<>(headers), JsonNode.class, method, path);
        assertThat(result.getStatusCode()).isEqualTo(HttpStatus.OK);
        assertThat(result.getHeaders().getContentType().isCompatibleWith(MediaType.APPLICATION_JSON)).isTrue();
        return result.getBody();
    }

    @Test
    void naverPreservesLeadingZerosAndKoreanName() {
        ResponseEntity<JsonNode> response = http.postForEntity(SOCIAL,
                Map.of("provider", "naver", "token", "naver-test"), JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        JsonNode user = response.getBody();
        assertThat(user.path("id").stringValue()).isEqualTo("00123");
        assertThat(user.path("name").stringValue()).isEqualTo("김하늘");
        assertThat(user.path("email").stringValue()).isEqualTo("sky@example.test");
    }

    @Test
    void kakaoConvertsLargeNumericIdToStringAndMissingEmailToNull() {
        ResponseEntity<JsonNode> response = http.postForEntity(SOCIAL,
                Map.of("provider", "kakao", "token", "kakao-test"), JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        JsonNode user = response.getBody();
        assertThat(user.path("id").stringValue()).isEqualTo("9007199254740993");
        assertThat(user.path("name").stringValue()).isEqualTo("별빛");
        assertThat(user.path("email").isNull()).isTrue();
    }

    @Test
    void rejectedNaverResultBecomesBusinessErrorJson() {
        ResponseEntity<JsonNode> response = http.postForEntity(SOCIAL,
                Map.of("provider", "naver", "token", "rejected"), JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.BAD_REQUEST);
        JsonNode error = response.getBody();
        assertThat(error.path("status").isIntegralNumber()).isTrue();
        assertThat(error.path("status").intValue()).isEqualTo(400);
        assertThat(error.path("code").stringValue()).isEqualTo("B001");
        assertThat(error.path("errors").isArray()).isTrue();
        assertThat(LocalDateTime.parse(error.path("timestamp").stringValue())).isNotNull();
    }
}

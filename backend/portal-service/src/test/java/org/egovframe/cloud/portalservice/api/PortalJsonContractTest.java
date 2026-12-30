package org.egovframe.cloud.portalservice.api;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.Map;

import org.egovframe.cloud.portalservice.support.AuthorizedHttpTest;
import org.egovframe.cloud.portalservice.support.UserServiceAuthorizationStub;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.resttestclient.TestRestTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.context.jdbc.Sql;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.BooleanNode;

// Config 서버 없이 config/portal-service.yml의 응답 미디어 유형을 적용합니다.
@TestPropertySource(properties = "springdoc.default-produces-media-type=application/json")
class PortalJsonContractTest extends AuthorizedHttpTest {

    private static final String CODES = "/api/v1/codes";

    @Autowired
    private TestRestTemplate http;

    @Test
    void groupedDocumentDescribesCodeCreationAndLookup() {
        ResponseEntity<JsonNode> response = anonymousClient().getForEntity("/v3/api-docs/portal-service", JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        assertThat(response.getHeaders().getContentType().isCompatibleWith(MediaType.APPLICATION_JSON)).isTrue();
        JsonNode doc = response.getBody();
        JsonNode paths = doc.path("paths");
        assertThat(paths.path(CODES).at("/post/requestBody/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/CodeSaveRequestDto");
        assertThat(paths.path(CODES + "/{codeId}").at("/get/responses/200/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/CodeResponseDto");
        JsonNode schemas = doc.at("/components/schemas");
        assertThat(schemas.at("/CodeSaveRequestDto/properties/codeId/type").stringValue()).isEqualTo("string");
        JsonNode code = schemas.at("/CodeResponseDto/properties");
        assertThat(code.at("/codeName/type").stringValue()).isEqualTo("string");
        assertThat(code.at("/sortSeq/type").stringValue()).isEqualTo("integer");
        assertThat(code.at("/useAt/type").stringValue()).isEqualTo("boolean");
    }

    @Test
    @Sql(statements = "delete from code where code_id = 'JSON_CONTRACT'", executionPhase = Sql.ExecutionPhase.AFTER_TEST_METHOD)
    void codeDetailPreservesWireTypesAfterAuthorizedWrite() {
        UserServiceAuthorizationStub.clearCalls();
        ResponseEntity<String> created = http.postForEntity(CODES,
                Map.of("codeId", "JSON_CONTRACT", "codeName", "안내 분류", "sortSeq", 17, "useAt", true), String.class);
        assertThat(created.getStatusCode()).isEqualTo(HttpStatus.CREATED);
        assertThat(created.getBody()).isEqualTo("JSON_CONTRACT");

        ResponseEntity<JsonNode> response = http.getForEntity(CODES + "/{id}", JsonNode.class, created.getBody());
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        JsonNode code = response.getBody();
        assertThat(code.path("codeId").stringValue()).isEqualTo("JSON_CONTRACT");
        assertThat(code.path("codeName").stringValue()).isEqualTo("안내 분류");
        assertThat(code.path("codeDescription").isNull()).isTrue();
        assertThat(code.path("sortSeq").isIntegralNumber()).isTrue();
        assertThat(code.path("sortSeq").intValue()).isEqualTo(17);
        assertThat(code.path("useAt")).isEqualTo(BooleanNode.TRUE);
        assertThat(code.path("readonly")).isEqualTo(BooleanNode.FALSE);
        assertThat(UserServiceAuthorizationStub.calls()).extracting(call -> call.httpMethod() + " " + call.requestPath())
                .containsExactly("POST /portal-service/api/v1/codes", "GET /portal-service/api/v1/codes/JSON_CONTRACT");
    }
}

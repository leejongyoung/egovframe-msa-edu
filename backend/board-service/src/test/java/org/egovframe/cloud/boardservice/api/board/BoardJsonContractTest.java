package org.egovframe.cloud.boardservice.api.board;

import static org.assertj.core.api.Assertions.assertThat;

import org.egovframe.cloud.boardservice.support.AuthorizedHttpTest;
import org.egovframe.cloud.boardservice.support.UserServiceAuthorizationStub;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.resttestclient.TestRestTemplate;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.context.jdbc.Sql;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.BooleanNode;

// Config 서버 없이 config/board-service.yml의 응답 미디어 유형을 적용합니다.
@TestPropertySource(properties = "springdoc.default-produces-media-type=application/json")
class BoardJsonContractTest extends AuthorizedHttpTest {

    private static final String BOARDS = "/api/v1/boards";

    @Autowired
    private TestRestTemplate http;

    @Test
    void groupedDocumentDescribesBoardCreation() {
        ResponseEntity<JsonNode> response = http.getForEntity("/v3/api-docs/board-service", JsonNode.class);
        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.OK);
        assertThat(response.getHeaders().getContentType().isCompatibleWith(MediaType.APPLICATION_JSON)).isTrue();
        JsonNode doc = response.getBody();
        JsonNode post = doc.path("paths").path(BOARDS).path("post");
        assertThat(post.at("/requestBody/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/BoardSaveRequestDto");
        assertThat(post.at("/responses/201/content/application~1json/schema/$ref").stringValue())
                .isEqualTo("#/components/schemas/BoardResponseDto");
        JsonNode schemas = doc.at("/components/schemas");
        assertThat(schemas.at("/BoardSaveRequestDto/properties/boardName/type").stringValue()).isEqualTo("string");
        JsonNode board = schemas.at("/BoardResponseDto/properties");
        assertThat(board.at("/boardNo/type").stringValue()).isEqualTo("integer");
        assertThat(board.at("/editorUseAt/type").stringValue()).isEqualTo("boolean");
        assertThat(board.at("/uploadLimitSize/type").stringValue()).isEqualTo("number");
    }

    @Test
    @Sql(statements = "delete from board where board_name = '계약 검증 게시판'", executionPhase = Sql.ExecutionPhase.AFTER_TEST_METHOD)
    void authorizedPostPreservesJsonTypesAndNulls() {
        String body = """
                {"boardName":"계약 검증 게시판","skinTypeCode":"01","titleDisplayLength":30,
                 "postDisplayCount":10,"pageDisplayCount":5,"newDisplayDayCount":3,
                 "editorUseAt":true,"userWriteAt":false,"commentUseAt":true,"uploadUseAt":false,
                 "uploadLimitCount":null,"uploadLimitSize":null}
                """;
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.APPLICATION_JSON);
        UserServiceAuthorizationStub.clearCalls();
        ResponseEntity<JsonNode> response = http.postForEntity(BOARDS, new HttpEntity<>(body, headers), JsonNode.class);

        assertThat(response.getStatusCode()).isEqualTo(HttpStatus.CREATED);
        JsonNode board = response.getBody();
        assertThat(board.path("boardNo").isIntegralNumber()).isTrue();
        assertThat(board.path("boardName").stringValue()).isEqualTo("계약 검증 게시판");
        assertThat(board.path("editorUseAt")).isEqualTo(BooleanNode.TRUE);
        assertThat(board.path("userWriteAt")).isEqualTo(BooleanNode.FALSE);
        assertThat(board.path("uploadLimitCount").isNull()).isTrue();
        assertThat(board.path("uploadLimitSize").isNull()).isTrue();
        assertThat(UserServiceAuthorizationStub.calls()).extracting(call -> call.httpMethod() + " " + call.requestPath())
                .containsExactly("POST /board-service/api/v1/boards");
    }
}

package org.egovframe.cloud.apigateway.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.boot.test.context.SpringBootTest.WebEnvironment.RANDOM_PORT;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.test.context.ActiveProfiles;

@ActiveProfiles(profiles = "test")
@SpringBootTest(webEnvironment = RANDOM_PORT)
class MessageSourceConfigTest {

    @Autowired
    private TestRestTemplate restTemplate;

    @Test
    void 특수문자가_포함된_외부_경로에서_메시지를_읽는다(@TempDir Path temp) throws IOException {
        Path directory = Files.createDirectory(temp.resolve("공유 메시지 #1"));
        Files.writeString(directory.resolve("messages_ko.properties"), "sample=외부 메시지\n");

        var source = new MessageSourceConfig().messageSource(directory.toString(), "default");

        assertThat(source.getMessage("sample", null, Locale.KOREAN)).isEqualTo("외부 메시지");
    }

    @Test
    void 메세지를_외부위치에서_읽어온다() {
        // when
        String message = restTemplate.getForObject("/api/v1/messages/common.login/ko", String.class);

        // then
        assertThat(message).isEqualTo("로그인");
    }
}
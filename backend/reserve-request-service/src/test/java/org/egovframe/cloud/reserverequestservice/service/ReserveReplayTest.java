package org.egovframe.cloud.reserverequestservice.service;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.UUID;

import org.egovframe.cloud.common.util.MessageUtil;
import org.egovframe.cloud.reserverequestservice.config.R2dbcConfig;
import org.egovframe.cloud.reserverequestservice.domain.Reserve;
import org.egovframe.cloud.reserverequestservice.domain.ReserveRepository;
import org.egovframe.rte.fdl.cmmn.trace.LeaveaTrace;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.context.support.StaticMessageSource;
import org.springframework.data.r2dbc.core.R2dbcEntityTemplate;
import org.springframework.data.r2dbc.repository.config.EnableR2dbcRepositories;
import org.springframework.r2dbc.connection.R2dbcTransactionManager;
import org.springframework.security.authentication.TestingAuthenticationToken;
import org.springframework.security.core.context.ReactiveSecurityContextHolder;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.junit.jupiter.SpringJUnitConfig;
import org.springframework.transaction.annotation.EnableTransactionManagement;

import io.r2dbc.spi.ConnectionFactory;

@SpringJUnitConfig(ReserveReplayTest.Database.class)
@ActiveProfiles("test")
class ReserveReplayTest {
    @TestConfiguration
    @EnableTransactionManagement
    @EnableR2dbcRepositories(basePackageClasses = ReserveRepository.class)
    @Import(R2dbcConfig.class)
    static class Database {
        @Bean R2dbcEntityTemplate r2dbcEntityTemplate(ConnectionFactory factory) {
            return new R2dbcEntityTemplate(factory);
        }

        @Bean R2dbcTransactionManager transactions(ConnectionFactory factory) {
            return new R2dbcTransactionManager(factory);
        }

        @Bean LeaveaTrace leaveaTrace() {
            return new LeaveaTrace();
        }

        @Bean StaticMessageSource messageSource() {
            return new StaticMessageSource();
        }

        @Bean MessageUtil messageUtil() {
            return new MessageUtil();
        }

        @Bean ReserveService service(ReserveRepository repository) {
            return new ReserveService(repository, null, null, null);
        }
    }

    @Autowired ReserveRepository repository;
    @Autowired ReserveService service;

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void originalDecisionSurvivesRedeliveryAndReservationRemoval(boolean accepted) {
        String id = UUID.randomUUID().toString();
        repository.insert(Reserve.builder().reserveId(id).userId("owner").reserveStatusId("request").build()).block();
        var owner = ReactiveSecurityContextHolder.withAuthentication(new TestingAuthenticationToken("owner", null, "ROLE_USER"));
        assertThat(service.streamState(id).contextWrite(owner).block()).isEqualTo("pending");
        assertThat(service.recordResult(id, accepted).block()).isTrue();
        assertThat(service.recordResult(id, accepted).block()).isFalse();
        assertThat(service.recordResult(id, !accepted).block()).isFalse();
        assertThat(service.streamState(id).contextWrite(owner).block()).isEqualTo(Boolean.toString(accepted));
        assertThat(repository.streamState(id, "other").blockOptional()).isEmpty();
        if (accepted) {
            assertThat(repository.findById(id).block().getReserveStatusId()).isEqualTo("approve");
        } else {
            assertThat(repository.existsById(id).block()).isFalse();
        }
    }
}

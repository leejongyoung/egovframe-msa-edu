package org.egovframe.cloud.reserverequestservice.api;

import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Properties;

import org.egovframe.cloud.reserverequestservice.config.MessageListenerContainerFactory;
import org.egovframe.cloud.reserverequestservice.service.ReserveService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.amqp.core.AmqpAdmin;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageListener;
import org.springframework.amqp.rabbit.listener.MessageListenerContainer;

import reactor.core.publisher.Mono;
import reactor.test.StepVerifier;

class ReserveResultStreamTest {

    private final MessageListenerContainerFactory factory = mock(MessageListenerContainerFactory.class);
    private final MessageListenerContainer container = mock(MessageListenerContainer.class);
    private final AmqpAdmin admin = mock(AmqpAdmin.class);
    private final ReserveService service = mock(ReserveService.class);
    private final ReserveApiController controller = new ReserveApiController(service, factory, admin, null);

    @BeforeEach
    void pending() {
        when(service.streamState(anyString())).thenReturn(Mono.just("pending"));
        when(admin.getQueueProperties(anyString())).thenReturn(new Properties());
    }

    @ParameterizedTest
    @ValueSource(strings = {"true", "false"})
    void reconnectAfterCompletionReplaysOnlyTheDecision(String decision) {
        when(service.streamState("done")).thenReturn(Mono.just(decision));
        StepVerifier.create(controller.receiveReservationResult("done"))
                .expectNext(decision).expectComplete().verify(Duration.ofSeconds(5));
        verifyNoInteractions(factory);
        verify(admin).deleteQueue("done");
    }

    @Test
    void disconnectBeforeCommitRecoversWithoutThePreviousQueue() {
        when(admin.getQueueProperties("retry")).thenReturn(null);
        when(service.streamState("retry")).thenReturn(Mono.just("pending")).thenReturn(Mono.just("false"));
        StepVerifier.withVirtualTime(() -> controller.receiveReservationResult("retry"))
                .expectSubscription().thenAwait(Duration.ofSeconds(5))
                .expectNext("false").expectComplete().verify(Duration.ofSeconds(3));
        verifyNoInteractions(factory);
    }

    private void deliver(String result) {
        ArgumentCaptor<MessageListener> listener = ArgumentCaptor.forClass(MessageListener.class);
        verify(container).setupMessageListener(listener.capture());
        listener.getValue().onMessage(new Message(result.getBytes(StandardCharsets.UTF_8)));
    }

    @ParameterizedTest
    @ValueSource(strings = {"true", "false"})
    void resultAfterHeartbeatEndsStream(String result) {
        when(factory.createMessageListenerContainer("late")).thenReturn(container);
        StepVerifier.withVirtualTime(() -> controller.receiveReservationResult("late"))
                .expectSubscription()
                .thenAwait(Duration.ofSeconds(6))
                .then(() -> deliver(result))
                .thenAwait(Duration.ofSeconds(15))
                .expectNext("no news is good news", result)
                .expectComplete()
                .verify(Duration.ofSeconds(3));
        verify(container).stop();
        verify(admin).deleteQueue("late");
    }

    @Test
    void cancellationBeforeResultReleasesQueue() {
        when(factory.createMessageListenerContainer("pending")).thenReturn(container);
        StepVerifier.withVirtualTime(() -> controller.receiveReservationResult("pending"))
                .expectSubscription()
                .thenAwait(Duration.ofSeconds(5))
                .expectNext("no news is good news")
                .thenCancel()
                .verify(Duration.ofSeconds(3));
        verify(container).stop();
        verify(admin).deleteQueue("pending");
    }
}

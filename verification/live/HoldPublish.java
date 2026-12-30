import com.sun.jdi.Bootstrap;
import com.sun.jdi.event.BreakpointEvent;
import com.sun.jdi.request.EventRequest;

/** Test-only breakpoint on the live worker's loopback interface, after the database commit. */
class HoldPublish {
    public static void main(String[] args) throws Exception {
        var socket = Bootstrap.virtualMachineManager().attachingConnectors().stream()
                .filter(connector -> connector.name().equals("com.sun.jdi.SocketAttach"))
                .findFirst().orElseThrow();
        var options = socket.defaultArguments();
        options.get("hostname").setValue("127.0.0.1");
        options.get("port").setValue("5005");
        var vm = socket.attach(options);
        try {
            var type = vm.classesByName("org.egovframe.cloud.reserveitemservice.config.ReserveEventConfig").get(0);
            var publish = type.methodsByName("publishResult").get(0);
            var stop = vm.eventRequestManager().createBreakpointRequest(publish.location());
            stop.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
            stop.enable();
            System.out.println("armed");
            while (true) {
                var events = vm.eventQueue().remove(60000);
                if (events == null) throw new IllegalStateException("No inventory publication");
                if (events.stream().anyMatch(BreakpointEvent.class::isInstance)) {
                    System.out.println("committed");
                    // The harness checks MySQL and RabbitMQ before killing this container.
                    System.in.read();
                    return;
                }
                events.resume();
            }
        } finally {
            vm.dispose();
        }
    }
}

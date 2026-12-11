// JMeter 5.6.3 keeps HttpMetricsSender package-private.
package org.apache.jmeter.visualizers.backend.influxdb;

/** Keeps JMeter interval counts out of the receiver's reserved histogram fields. */
public final class AlloyJMeterSender extends HttpMetricsSender {
    @Override
    public void addMetric(String measurement, String tags, String fields, long timestamp) {
        // JMeter's numeric sampler/aggregate fields begin with count=; its
        // annotations and internal-thread points do not. Leave them untouched.
        if (fields.startsWith("count=")) {
            fields = "requests=" + fields.substring("count=".length());
        }
        super.addMetric(measurement, tags, fields, timestamp);
    }
}

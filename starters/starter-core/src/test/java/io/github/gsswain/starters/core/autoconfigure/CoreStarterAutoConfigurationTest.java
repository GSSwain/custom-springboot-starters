package io.github.gsswain.starters.core.autoconfigure;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import io.github.gsswain.starters.core.properties.CoreStarterProperties;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.boot.autoconfigure.AutoConfigurations;
import org.springframework.boot.micrometer.metrics.autoconfigure.MeterRegistryCustomizer;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

class CoreStarterAutoConfigurationTest {

  private final ApplicationContextRunner contextRunner =
      new ApplicationContextRunner()
          .withConfiguration(AutoConfigurations.of(CoreStarterAutoConfiguration.class));

  @Test
  void registersPropertiesAndCommonMetricsTagsByDefault() {
    contextRunner
        .withPropertyValues("spring.application.name=orders-svc", "custom.core.environment=prod")
        .run(context -> {
          assertThat(context).hasSingleBean(CoreStarterProperties.class);
          assertThat(context).hasBean("customCommonMetricsTagsCustomizer");

          CoreStarterProperties props = context.getBean(CoreStarterProperties.class);
          assertThat(props.enabled()).isTrue();
          assertThat(props.environment()).isEqualTo("prod");
          assertThat(props.logging().format()).isEqualTo(CoreStarterProperties.LogFormat.JSON);
          assertThat(props.tracing().enabled()).isTrue();
          assertThat(props.tracing().samplingProbability()).isEqualTo(1.0);

          @SuppressWarnings("unchecked")
          MeterRegistryCustomizer<MeterRegistry> customizer =
              context.getBean("customCommonMetricsTagsCustomizer", MeterRegistryCustomizer.class);
          SimpleMeterRegistry registry = new SimpleMeterRegistry();
          customizer.customize(registry);
          registry.counter("orders.created").increment();

          var meter = registry.find("orders.created").counter();
          assertThat(meter).isNotNull();
          assertThat(meter.getId().getTag("application")).isEqualTo("orders-svc");
          assertThat(meter.getId().getTag("environment")).isEqualTo("prod");
        });
  }

  @Test
  void backsOffWhenDisabled() {
    contextRunner
        .withPropertyValues("custom.core.enabled=false")
        .run(context -> {
          assertThat(context).doesNotHaveBean(CoreStarterAutoConfiguration.class);
          assertThat(context).doesNotHaveBean("customCommonMetricsTagsCustomizer");
        });
  }

  @Test
  void respectsUserProvidedCustomizerBean() {
    MeterRegistryCustomizer<MeterRegistry> custom =
        registry -> registry.config().commonTags("custom", "yes");

    contextRunner
        .withBean("customCommonMetricsTagsCustomizer", MeterRegistryCustomizer.class, () -> custom)
        .run(context ->
            assertThat(context.getBean("customCommonMetricsTagsCustomizer")).isSameAs(custom));
  }

  @Test
  void appliesRecordDefaultsAndValidatesSamplingRange() {
    CoreStarterProperties props = new CoreStarterProperties(true, " ", null, null);
    assertThat(props.environment()).isEqualTo("local");
    assertThat(props.logging().format()).isEqualTo(CoreStarterProperties.LogFormat.JSON);
    assertThat(props.tracing().enabled()).isTrue();
    assertThat(props.tracing().samplingProbability()).isEqualTo(1.0);

    CoreStarterProperties.Logging logging = new CoreStarterProperties.Logging(null, "proj-1");
    assertThat(logging.format()).isEqualTo(CoreStarterProperties.LogFormat.JSON);

    assertThatThrownBy(() -> new CoreStarterProperties.Tracing(true, -0.1))
        .isInstanceOf(IllegalArgumentException.class);
    assertThatThrownBy(() -> new CoreStarterProperties.Tracing(true, 1.5))
        .isInstanceOf(IllegalArgumentException.class);
  }
}

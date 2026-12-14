package io.github.gsswain.starters.core.autoconfigure;

import io.github.gsswain.starters.core.observability.CommonMetricsTagsCustomizer;
import io.github.gsswain.starters.core.properties.CoreStarterProperties;
import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.boot.autoconfigure.AutoConfiguration;
import org.springframework.boot.autoconfigure.condition.ConditionalOnClass;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.micrometer.metrics.autoconfigure.MeterRegistryCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.core.env.Environment;

/** Core auto-configuration for {@code springboot-starter-core}. */
@AutoConfiguration
@EnableConfigurationProperties(CoreStarterProperties.class)
@ConditionalOnProperty(
    prefix = "custom.core",
    name = "enabled",
    havingValue = "true",
    matchIfMissing = true)
public class CoreStarterAutoConfiguration {

  /**
   * Registers common Micrometer tags ({@code application}, {@code environment}) unless overridden.
   *
   * @param properties core starter properties
   * @param environment active Spring environment
   * @return meter registry customizer
   */
  @Bean
  @ConditionalOnClass(MeterRegistry.class)
  @ConditionalOnMissingBean(name = "customCommonMetricsTagsCustomizer")
  public MeterRegistryCustomizer<MeterRegistry> customCommonMetricsTagsCustomizer(
      CoreStarterProperties properties, Environment environment) {
    String appName = environment.getProperty("spring.application.name", "unknown");
    return new CommonMetricsTagsCustomizer(appName, properties.environment());
  }
}

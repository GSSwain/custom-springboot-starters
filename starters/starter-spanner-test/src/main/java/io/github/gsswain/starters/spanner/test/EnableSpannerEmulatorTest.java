package io.github.gsswain.starters.spanner.test;

import java.lang.annotation.Documented;
import java.lang.annotation.ElementType;
import java.lang.annotation.Inherited;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.boot.autoconfigure.ImportAutoConfiguration;
import org.springframework.test.context.TestPropertySource;

/**
 * Enables zero-boilerplate Google Cloud Spanner emulator Testcontainers auto-configuration on a
 * test class and optionally declares inline DDL locations or database ID overrides.
 */
@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@Documented
@Inherited
@ImportAutoConfiguration(SpannerTestcontainersAutoConfiguration.class)
@TestPropertySource(properties = "custom.spanner.test.enabled=true")
@ExtendWith(SpannerEmulatorTestExtension.class)
public @interface EnableSpannerEmulatorTest {

  /**
   * Optional classpath/resource patterns overriding or supplementing {@code
   * custom.spanner.test.ddl-locations} for this test class.
   *
   * @return DDL resource patterns
   */
  String[] ddlLocations() default {};

  /**
   * Optional database ID override (defaults to {@code custom.spanner.test.database}).
   *
   * @return database ID
   */
  String database() default "";
}

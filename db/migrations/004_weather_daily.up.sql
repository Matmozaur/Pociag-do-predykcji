-- 004_weather_daily.up.sql
-- Inputs of the delay model that the pipeline did not store yet:
--   * weather_daily: one forecast row per date for the whole country (16 voivodeship capitals),
--     written by sync_weather. A past date keeps the last forecast stored for it;
--   * an index for finding every run of one train (carrier and number) across schedules.

BEGIN;

CREATE TABLE weather_daily (
    date             DATE PRIMARY KEY,
    temp_min_mean    DOUBLE PRECISION NOT NULL,   -- temperatures in degrees Celsius
    temp_min_lowest  DOUBLE PRECISION NOT NULL,
    temp_max_mean    DOUBLE PRECISION NOT NULL,
    temp_max_highest DOUBLE PRECISION NOT NULL,
    precip_mean      DOUBLE PRECISION NOT NULL,   -- precipitation and rain in mm
    precip_max       DOUBLE PRECISION NOT NULL,
    rain_mean        DOUBLE PRECISION NOT NULL,
    snow_mean        DOUBLE PRECISION NOT NULL,   -- precipitation that fell as snow, mm of water
    snow_max         DOUBLE PRECISION NOT NULL,
    humidity_mean    DOUBLE PRECISION NOT NULL,   -- relative humidity in %
    wind_gust_max    DOUBLE PRECISION NOT NULL,   -- km/h
    wet_city_share   DOUBLE PRECISION NOT NULL,   -- share of cities with >= 1 mm
    is_forecast      BOOLEAN NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX trains_carrier_number_idx ON trains (carrier_code, number);

COMMIT;

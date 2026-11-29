-- 004_weather_daily.down.sql

BEGIN;

DROP INDEX trains_carrier_number_idx;
DROP TABLE weather_daily;

COMMIT;

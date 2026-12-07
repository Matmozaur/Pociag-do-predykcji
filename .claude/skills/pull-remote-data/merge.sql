-- Run by pull.sh on the target (local) database, in one transaction: copies the curated tables of
-- the source ($SRC_URL, a read-only connection) into temp tables, then merges them by natural key.
-- trains and operations get local ids, so their children are re-keyed through train_map / run_map.
-- Temp tables and views go away when psql disconnects.
-- Rules mirror the Airflow writer (airflow/plugins/pociag_processing/repository.py).

\set ON_ERROR_STOP on
BEGIN;

CREATE TEMP TABLE src_stations (LIKE stations);
CREATE TEMP TABLE src_trains (LIKE trains);
CREATE TEMP TABLE src_schedule_stops (LIKE schedule_stops);
CREATE TEMP TABLE src_operations (LIKE operations);
CREATE TEMP TABLE src_operation_stops (LIKE operation_stops);
CREATE TEMP TABLE src_disruptions (LIKE disruptions);
CREATE TEMP TABLE src_disruption_history (LIKE disruption_history);
CREATE TEMP TABLE src_weather_daily (LIKE weather_daily);

-- Children before parents: rows are never deleted at the source, so every parent a child refers to
-- is in the later (newer) copy of its table.
\echo Copying operation_stops...
\copy src_operation_stops (operation_id, seq, station_id, planned_arrival, planned_departure, actual_arrival, actual_departure, arrival_delay, departure_delay, is_confirmed, is_cancelled) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.operation_stops (operation_id, seq, station_id, planned_arrival, planned_departure, actual_arrival, actual_departure, arrival_delay, departure_delay, is_confirmed, is_cancelled) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\echo Copying schedule_stops...
\copy src_schedule_stops (train_id, seq, station_id, arrival, departure, platform, track) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.schedule_stops (train_id, seq, station_id, arrival, departure, platform, track) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\echo Copying operations...
\copy src_operations (id, train_id, operating_date, status, updated_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.operations (id, train_id, operating_date, status, updated_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\echo Copying disruptions, disruption_history, weather_daily...
\copy src_disruptions (id, type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains, updated_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.disruptions (id, type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains, updated_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\copy src_disruption_history (id, type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains, first_seen_at, last_seen_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.disruption_history (id, type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains, first_seen_at, last_seen_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\copy src_weather_daily (date, temp_min_mean, temp_min_lowest, temp_max_mean, temp_max_highest, precip_mean, precip_max, rain_mean, snow_mean, snow_max, humidity_mean, wind_gust_max, wet_city_share, is_forecast, updated_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.weather_daily (date, temp_min_mean, temp_min_lowest, temp_max_mean, temp_max_highest, precip_mean, precip_max, rain_mean, snow_mean, snow_max, humidity_mean, wind_gust_max, wet_city_share, is_forecast, updated_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\echo Copying trains, stations...
\copy src_trains (id, schedule_id, order_id, name, number, category, carrier_code, carrier_name, operating_dates, updated_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.trains (id, schedule_id, order_id, name, number, category, carrier_code, carrier_name, operating_dates, updated_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)
\copy src_stations (id, name, city, latitude, longitude, updated_at) FROM PROGRAM 'psql "$SRC_URL" -Xq -v ON_ERROR_STOP=1 -c "COPY public.stations (id, name, city, latitude, longitude, updated_at) TO STDOUT (FORMAT binary)"' WITH (FORMAT binary)

ANALYZE src_stations, src_trains, src_schedule_stops, src_operations, src_operation_stops,
    src_disruptions, src_disruption_history, src_weather_daily;

-- Local writers (the Airflow DAGs) wait from here to COMMIT; readers are not blocked.
\echo Merging...
LOCK TABLE stations, trains, schedule_stops, operations, operation_stops, disruptions,
    disruption_history, weather_daily IN SHARE ROW EXCLUSIVE MODE;

CREATE TEMP VIEW source_counts AS
          SELECT 'stations' AS name, count(*) AS n FROM src_stations
UNION ALL SELECT 'trains', count(*) FROM src_trains
UNION ALL SELECT 'schedule_stops', count(*) FROM src_schedule_stops
UNION ALL SELECT 'operations', count(*) FROM src_operations
UNION ALL SELECT 'operation_stops', count(*) FROM src_operation_stops
UNION ALL SELECT 'disruptions', count(*) FROM src_disruptions
UNION ALL SELECT 'disruption_history', count(*) FROM src_disruption_history
UNION ALL SELECT 'weather_daily', count(*) FROM src_weather_daily;

CREATE TEMP VIEW local_counts AS
          SELECT 'stations' AS name, count(*) AS n FROM stations
UNION ALL SELECT 'trains', count(*) FROM trains
UNION ALL SELECT 'schedule_stops', count(*) FROM schedule_stops
UNION ALL SELECT 'operations', count(*) FROM operations
UNION ALL SELECT 'operation_stops', count(*) FROM operation_stops
UNION ALL SELECT 'disruptions', count(*) FROM disruptions
UNION ALL SELECT 'disruption_history', count(*) FROM disruption_history
UNION ALL SELECT 'weather_daily', count(*) FROM weather_daily;

CREATE TEMP TABLE counts AS
SELECT 'source' AS phase, name, n FROM source_counts
UNION ALL SELECT 'before', name, n FROM local_counts;

-- stations: the more recently updated row wins.
INSERT INTO stations AS l (id, name, city, latitude, longitude, updated_at)
SELECT id, name, city, latitude, longitude, updated_at FROM src_stations
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    city = EXCLUDED.city,
    latitude = EXCLUDED.latitude,
    longitude = EXCLUDED.longitude,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at > l.updated_at;

-- A train's remote stop list replaces the local one when the remote train is newer or the local one
-- has no stops. An empty remote list (a bare train, seen only in operations) never replaces one.
-- Decided before the upsert below moves updated_at.
CREATE TEMP TABLE pick_schedules AS
SELECT r.id AS src_id
FROM src_trains r
LEFT JOIN trains l USING (schedule_id, order_id)
WHERE EXISTS (SELECT 1 FROM src_schedule_stops s WHERE s.train_id = r.id)
  AND (l.id IS NULL OR r.updated_at > l.updated_at
       OR NOT EXISTS (SELECT 1 FROM schedule_stops s WHERE s.train_id = l.id));

-- trains: operating dates are united, as the writer does; each other column takes the newer row's
-- value unless that is NULL (a bare train has no name, number or carrier yet).
INSERT INTO trains AS l
    (schedule_id, order_id, name, number, category, carrier_code, carrier_name, operating_dates,
     updated_at)
SELECT schedule_id, order_id, name, number, category, carrier_code, carrier_name, operating_dates,
       updated_at
FROM src_trains
ON CONFLICT (schedule_id, order_id) DO UPDATE SET
    name = CASE WHEN EXCLUDED.updated_at > l.updated_at
                THEN COALESCE(EXCLUDED.name, l.name) ELSE COALESCE(l.name, EXCLUDED.name) END,
    number = CASE WHEN EXCLUDED.updated_at > l.updated_at
                  THEN COALESCE(EXCLUDED.number, l.number) ELSE COALESCE(l.number, EXCLUDED.number) END,
    category = CASE WHEN EXCLUDED.updated_at > l.updated_at
                    THEN COALESCE(EXCLUDED.category, l.category)
                    ELSE COALESCE(l.category, EXCLUDED.category) END,
    carrier_code = CASE WHEN EXCLUDED.updated_at > l.updated_at
                        THEN COALESCE(EXCLUDED.carrier_code, l.carrier_code)
                        ELSE COALESCE(l.carrier_code, EXCLUDED.carrier_code) END,
    carrier_name = CASE WHEN EXCLUDED.updated_at > l.updated_at
                        THEN COALESCE(EXCLUDED.carrier_name, l.carrier_name)
                        ELSE COALESCE(l.carrier_name, EXCLUDED.carrier_name) END,
    operating_dates = ARRAY(
        SELECT DISTINCT d FROM unnest(l.operating_dates || EXCLUDED.operating_dates) AS d
        ORDER BY d
    ),
    updated_at = GREATEST(l.updated_at, EXCLUDED.updated_at);

CREATE TEMP TABLE train_map AS
SELECT r.id AS src_id, l.id AS dst_id
FROM src_trains r JOIN trains l USING (schedule_id, order_id);
CREATE UNIQUE INDEX ON train_map (src_id);
ANALYZE train_map;

DELETE FROM schedule_stops s
USING pick_schedules p JOIN train_map m USING (src_id)
WHERE s.train_id = m.dst_id;

INSERT INTO schedule_stops (train_id, seq, station_id, arrival, departure, platform, track)
SELECT m.dst_id, s.seq, s.station_id, s.arrival, s.departure, s.platform, s.track
FROM src_schedule_stops s
JOIN pick_schedules p ON p.src_id = s.train_id
JOIN train_map m ON m.src_id = s.train_id;

-- operations: the run with the later PLK snapshot wins; its stop list replaces the other one, under
-- the same rule as schedules.
CREATE TEMP TABLE src_runs AS
SELECT o.id AS src_id, m.dst_id AS train_id, o.operating_date, o.status, o.updated_at
FROM src_operations o JOIN train_map m ON m.src_id = o.train_id;
ANALYZE src_runs;

CREATE TEMP TABLE pick_runs AS
SELECT r.src_id
FROM src_runs r
LEFT JOIN operations l USING (train_id, operating_date)
WHERE EXISTS (SELECT 1 FROM src_operation_stops s WHERE s.operation_id = r.src_id)
  AND (l.id IS NULL OR r.updated_at > l.updated_at
       OR NOT EXISTS (SELECT 1 FROM operation_stops s WHERE s.operation_id = l.id));

INSERT INTO operations AS l (train_id, operating_date, status, updated_at)
SELECT train_id, operating_date, status, updated_at FROM src_runs
ON CONFLICT (train_id, operating_date) DO UPDATE SET
    status = EXCLUDED.status,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at > l.updated_at;

CREATE TEMP TABLE run_map AS
SELECT r.src_id, l.id AS dst_id
FROM src_runs r JOIN operations l USING (train_id, operating_date);
CREATE UNIQUE INDEX ON run_map (src_id);
ANALYZE run_map;

DELETE FROM operation_stops s
USING pick_runs p JOIN run_map m USING (src_id)
WHERE s.operation_id = m.dst_id;

INSERT INTO operation_stops (
    operation_id, seq, station_id, planned_arrival, planned_departure, actual_arrival,
    actual_departure, arrival_delay, departure_delay, is_confirmed, is_cancelled
)
SELECT m.dst_id, s.seq, s.station_id, s.planned_arrival, s.planned_departure, s.actual_arrival,
       s.actual_departure, s.arrival_delay, s.departure_delay, s.is_confirmed, s.is_cancelled
FROM src_operation_stops s
JOIN pick_runs p ON p.src_id = s.operation_id
JOIN run_map m ON m.src_id = s.operation_id;

-- disruptions holds only the latest PLK snapshot (ids are unique within one): keep the newer one.
DELETE FROM disruptions
WHERE (SELECT max(updated_at) FROM src_disruptions) > (SELECT max(updated_at) FROM disruptions);

INSERT INTO disruptions (
    id, type_code, start_station_id, end_station_id, message, date_from, date_to,
    affected_trains, updated_at
)
SELECT id, type_code, start_station_id, end_station_id, message, date_from, date_to,
       affected_trains, updated_at
FROM src_disruptions
WHERE NOT EXISTS (SELECT 1 FROM disruptions);

-- disruption_history: one row per distinct state; the seen-window becomes the union of both.
INSERT INTO disruption_history AS l (
    type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains,
    first_seen_at, last_seen_at
)
SELECT type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains,
       first_seen_at, last_seen_at
FROM src_disruption_history
ON CONFLICT (
    type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains
) DO UPDATE SET
    first_seen_at = LEAST(l.first_seen_at, EXCLUDED.first_seen_at),
    last_seen_at = GREATEST(l.last_seen_at, EXCLUDED.last_seen_at)
WHERE EXCLUDED.first_seen_at < l.first_seen_at OR EXCLUDED.last_seen_at > l.last_seen_at;

-- weather_daily: a past value beats a forecast (as in the writer); otherwise the newer row wins.
INSERT INTO weather_daily AS l (
    date, temp_min_mean, temp_min_lowest, temp_max_mean, temp_max_highest, precip_mean,
    precip_max, rain_mean, snow_mean, snow_max, humidity_mean, wind_gust_max, wet_city_share,
    is_forecast, updated_at
)
SELECT date, temp_min_mean, temp_min_lowest, temp_max_mean, temp_max_highest, precip_mean,
       precip_max, rain_mean, snow_mean, snow_max, humidity_mean, wind_gust_max, wet_city_share,
       is_forecast, updated_at
FROM src_weather_daily
ON CONFLICT (date) DO UPDATE SET
    temp_min_mean = EXCLUDED.temp_min_mean,
    temp_min_lowest = EXCLUDED.temp_min_lowest,
    temp_max_mean = EXCLUDED.temp_max_mean,
    temp_max_highest = EXCLUDED.temp_max_highest,
    precip_mean = EXCLUDED.precip_mean,
    precip_max = EXCLUDED.precip_max,
    rain_mean = EXCLUDED.rain_mean,
    snow_mean = EXCLUDED.snow_mean,
    snow_max = EXCLUDED.snow_max,
    humidity_mean = EXCLUDED.humidity_mean,
    wind_gust_max = EXCLUDED.wind_gust_max,
    wet_city_share = EXCLUDED.wet_city_share,
    is_forecast = EXCLUDED.is_forecast,
    updated_at = EXCLUDED.updated_at
WHERE (l.is_forecast AND NOT EXCLUDED.is_forecast)
   OR (l.is_forecast = EXCLUDED.is_forecast AND EXCLUDED.updated_at > l.updated_at);

INSERT INTO counts SELECT 'after', name, n FROM local_counts;

SELECT name AS "table",
       max(n) FILTER (WHERE phase = 'source') AS "source rows",
       max(n) FILTER (WHERE phase = 'before') AS "local before",
       max(n) FILTER (WHERE phase = 'after') AS "local after",
       max(n) FILTER (WHERE phase = 'after') - max(n) FILTER (WHERE phase = 'before') AS added
FROM counts
GROUP BY name
ORDER BY name;

\if :dry_run
ROLLBACK;
\echo Dry run: rolled back, the local database is unchanged.
\else
COMMIT;
\echo Merged into the local database.
\endif

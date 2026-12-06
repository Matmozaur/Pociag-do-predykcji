package repository_test

// SQL against a real PostgreSQL with db/migrations applied. Skipped unless
// POCIAG_TEST_DATABASE_URL points at a disposable database; its public schema is recreated.

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"

	"github.com/pociag-do-predykcji/services/go/api/internal/position"
	"github.com/pociag-do-predykcji/services/go/api/internal/repository"
	"github.com/pociag-do-predykcji/services/go/api/internal/service"
)

// at is 14:00 in Warsaw on 4 October 2026.
var at = time.Date(2026, 10, 4, 12, 0, 0, 0, time.UTC)

const seed = `
INSERT INTO stations (id, name, city, latitude, longitude) VALUES
    (1, 'Warszawa Centralna', 'Warszawa', 52.23, 21.00),
    (2, 'Warszawa Wschodnia', 'Warszawa', 52.25, 21.05),
    (3, 'Łódź Fabryczna', 'Łódź', 51.77, 19.47),
    (4, 'Kraków Główny', NULL, 50.07, 19.95),
    (5, 'Koluszki', NULL, NULL, NULL);

INSERT INTO trains (id, schedule_id, order_id, name, number, category, carrier_code, carrier_name, operating_dates)
VALUES
    (10, 2026, 100, NULL, '1300', 'IC', 'IC', 'PKP Intercity', '{2026-10-04,2026-10-05}'),
    (11, 2026, 101, 'Łodzianka', '5000', 'R', 'PR', 'POLREGIO', '{2026-10-04}'),
    (12, 2026, 102, NULL, NULL, NULL, NULL, NULL, '{}');

-- Train 10: Warszawa Wschodnia 13:00 → Warszawa Centralna 13:10 → Koluszki → Kraków Główny 16:00.
-- Train 11: Łódź Fabryczna 13:30 → Koluszki → Warszawa Centralna 14:30 (next day offsets for one stop).
INSERT INTO schedule_stops (train_id, seq, station_id, arrival, departure, platform, track) VALUES
    (10, 1, 2, NULL, '13:00', '1', '2'),
    (10, 2, 1, '13:08', '13:10', '3', '5'),
    (10, 3, 5, '13:50', '13:51', NULL, NULL),
    (10, 4, 4, '16:00', NULL, '4', '1'),
    (11, 1, 3, NULL, '13:30', '2', NULL),
    (11, 2, 5, '14:00', '14:01', NULL, NULL),
    (11, 3, 1, '1 day 00:30', NULL, '6', '12');

INSERT INTO operations (id, train_id, operating_date, status, updated_at) VALUES
    (100, 10, '2026-10-04', 'P', '2026-10-04T11:58:00Z'),
    (101, 11, '2026-10-04', 'S', '2026-10-04T11:58:00Z'),
    (102, 12, '2026-10-04', 'P', '2026-10-04T11:00:00Z'),
    (103, 10, '2026-10-03', 'X', '2026-10-04T11:58:00Z'),
    (104, 11, '2026-10-03', 'C', '2026-10-04T11:58:00Z');

INSERT INTO operation_stops (operation_id, seq, station_id, planned_arrival, planned_departure,
    actual_arrival, actual_departure, arrival_delay, departure_delay, is_confirmed, is_cancelled) VALUES
    (100, 1, 2, NULL, '2026-10-04T11:00Z', NULL, '2026-10-04T11:04Z', NULL, 4, true, false),
    (100, 2, 1, '2026-10-04T11:08Z', '2026-10-04T11:10Z', '2026-10-04T11:12Z', '2026-10-04T11:14Z', 4, 4, true, false),
    (100, 3, 5, '2026-10-04T11:50Z', '2026-10-04T11:51Z', NULL, NULL, 6, 6, false, true),
    (100, 4, 4, '2026-10-04T14:00Z', NULL, '2026-10-04T14:06Z', NULL, 6, NULL, false, false),
    (101, 1, 3, NULL, '2026-10-04T13:30Z', NULL, '2026-10-04T13:30Z', NULL, NULL, false, false),
    (101, 2, 1, '2026-10-04T14:30Z', NULL, '2026-10-04T14:30Z', NULL, NULL, NULL, false, false),
    (102, 1, 3, NULL, '2026-10-04T11:30Z', NULL, NULL, NULL, NULL, false, false),
    (102, 2, 1, '2026-10-04T12:30Z', NULL, NULL, NULL, NULL, NULL, false, false),
    (103, 1, 1, '2026-10-04T11:30Z', '2026-10-04T11:31Z', NULL, NULL, NULL, NULL, false, true),
    (104, 1, 1, '2026-10-04T10:00Z', NULL, '2026-10-04T10:20Z', NULL, 20, NULL, true, false);

INSERT INTO disruptions (id, type_code, start_station_id, end_station_id, message, date_from, date_to, affected_trains)
VALUES
    (1, 'utr_32', 3, 5, 'Komunikacja zastępcza', '2026-10-04', '2026-10-05', 12),
    (2, NULL, NULL, NULL, 'Awaria', '2026-10-04', '2026-10-04', 1);
`

func setup(t *testing.T) *repository.Repository {
	t.Helper()
	url := os.Getenv("POCIAG_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("POCIAG_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	files, err := filepath.Glob(filepath.Join("..", "..", "..", "..", "..", "db", "migrations", "*.up.sql"))
	if err != nil || len(files) == 0 {
		t.Fatalf("no migrations found: %v", err)
	}
	sqls := []string{"DROP SCHEMA public CASCADE; CREATE SCHEMA public;"}
	for _, file := range files { // Glob sorts, so 001_ runs before 002_
		migration, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		sqls = append(sqls, string(migration))
	}
	for _, sql := range append(sqls, seed) {
		if _, err := pool.Exec(ctx, sql); err != nil {
			t.Fatal(err)
		}
	}
	return repository.New(pool)
}

func equal[T any](t *testing.T, name string, got, want T) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Errorf("%s = %#v, want %#v", name, got, want)
	}
}

func check(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestRepository(t *testing.T) {
	repo := setup(t)
	ctx := context.Background()

	t.Run("search stations ranks prefix matches first", func(t *testing.T) {
		stations, err := repo.SearchStations(ctx, "warszawa", 10)
		check(t, err)
		equal(t, "names", []string{stations[0].Name, stations[1].Name}, []string{"Warszawa Centralna", "Warszawa Wschodnia"})
		stations, err = repo.SearchStations(ctx, "łódź", 10)
		check(t, err)
		equal(t, "by city", len(stations), 1)
	})

	t.Run("mapped stations have coordinates", func(t *testing.T) {
		stations, err := repo.ListMappedStations(ctx)
		check(t, err)
		equal(t, "count", len(stations), 4)
		_, err = repo.GetStation(ctx, 99)
		equal(t, "missing", errors.Is(err, service.ErrNotFound), true)
	})

	t.Run("board stops", func(t *testing.T) {
		stops, err := repo.ListBoardStops(ctx, 1, at.Add(-6*time.Hour), at.Add(12*time.Hour))
		check(t, err)
		ops := map[int64]service.BoardStop{}
		for _, s := range stops {
			ops[s.Run.OperationID] = s
		}
		// 103 is fully cancelled (X); 100, 101, 102 and 104 stop at station 1 in the window.
		equal(t, "operations", len(ops), 4)
		b := ops[100]
		equal(t, "platform from schedule", *b.Platform, "3")
		equal(t, "origin", *b.Origin, "Warszawa Wschodnia")
		equal(t, "destination", *b.Destination, "Kraków Główny")
		equal(t, "train", *b.Run.Train.CarrierName, "PKP Intercity")
		equal(t, "delay", *b.Stop.DepartureDelayMinutes, 4)
		equal(t, "bare train has no platform", ops[102].Platform, (*string)(nil))
	})

	t.Run("active runs", func(t *testing.T) {
		snapshot, err := repo.LatestSnapshot(ctx)
		check(t, err)
		equal(t, "snapshot", snapshot.UTC(), time.Date(2026, 10, 4, 11, 58, 0, 0, time.UTC))

		runs, err := repo.ListActiveRuns(ctx, at, snapshot.Add(-position.SnapshotWindow), position.OperatingDates(at))
		check(t, err)
		// 101 departs 13:30 (too early), 102 was not in recent snapshots, 103/104 are X/C.
		equal(t, "runs", len(runs), 1)
		run := runs[0]
		equal(t, "operation", run.OperationID, int64(100))
		equal(t, "cancelled stop dropped", len(run.Stops), 3)
		equal(t, "station name", *run.Stops[0].StationName, "Warszawa Wschodnia")
		equal(t, "coordinates", *run.Stops[2].Latitude, 50.07)
	})

	t.Run("run detail", func(t *testing.T) {
		run, err := repo.GetRun(ctx, 100)
		check(t, err)
		equal(t, "stops", len(run.Stops), 4)
		equal(t, "cancelled", run.Stops[2].IsCancelled, true)
		equal(t, "operating date", run.OperatingDate.Format(time.DateOnly), "2026-10-04")
		_, err = repo.GetRun(ctx, 999)
		equal(t, "missing", errors.Is(err, service.ErrNotFound), true)
	})

	t.Run("connections by station id and by city", func(t *testing.T) {
		date := time.Date(2026, 10, 4, 0, 0, 0, 0, time.UTC)
		byID, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date, From: service.Place{StationID: 2}, To: service.Place{StationID: 4},
		})
		check(t, err)
		equal(t, "by id", len(byID), 1)
		equal(t, "stops", [2]int{byID[0].From.Seq, byID[0].To.Seq}, [2]int{1, 4})
		equal(t, "duration", *byID[0].To.Arrival-*byID[0].From.Departure, 3*time.Hour)

		byCity, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date, From: service.Place{Name: "łódź"}, To: service.Place{Name: "Warszawa"},
		})
		check(t, err)
		equal(t, "by city", len(byCity), 1)
		equal(t, "overnight arrival", *byCity[0].To.Arrival, 24*time.Hour+30*time.Minute)

		reverse, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date, From: service.Place{StationID: 4}, To: service.Place{StationID: 2},
		})
		check(t, err)
		equal(t, "wrong direction", len(reverse), 0)

		filtered, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date.AddDate(0, 0, 1), From: service.Place{Name: "Warszawa"}, To: service.Place{Name: "Kraków"},
			Carriers: []string{"IC"}, Categories: []string{"IC"},
		})
		check(t, err)
		equal(t, "next day, filtered", len(filtered), 1)
		equal(t, "earliest departure", filtered[0].From.StationName, "Warszawa Wschodnia")
	})

	t.Run("train schedule", func(t *testing.T) {
		schedule, err := repo.GetTrainSchedule(ctx, 11)
		check(t, err)
		equal(t, "name", *schedule.Train.Name, "Łodzianka")
		equal(t, "dates", len(schedule.OperatingDates), 1)
		equal(t, "stops", len(schedule.Stops), 3)
		equal(t, "next day", *schedule.Stops[2].Arrival, 24*time.Hour+30*time.Minute)
		equal(t, "platform", *schedule.Stops[2].Platform, "6")
		_, err = repo.GetTrainSchedule(ctx, 999)
		equal(t, "missing", errors.Is(err, service.ErrNotFound), true)
	})

	t.Run("disruptions", func(t *testing.T) {
		disruptions, total, err := repo.ListDisruptions(ctx, 1, 0)
		check(t, err)
		equal(t, "total", total, 2)
		equal(t, "page", len(disruptions), 1)
		equal(t, "stations", [2]string{*disruptions[0].StartStation, *disruptions[0].EndStation},
			[2]string{"Łódź Fabryczna", "Koluszki"})
	})

	t.Run("statistics and freshness", func(t *testing.T) {
		stats, err := repo.GetDayStatistics(ctx, time.Date(2026, 10, 4, 0, 0, 0, 0, time.UTC),
			time.Date(2026, 10, 4, 11, 43, 0, 0, time.UTC))
		check(t, err)
		// 100 (P, confirmed delay 4), 101 (S), 102 (P but stale, so not started).
		equal(t, "stats", *stats, service.DayStatistics{
			Total: 3, InProgress: 1, Started: 1, Rated: 1, OnTime: 1, AvgDelay: ptr(4.0),
		})

		f, err := repo.GetFreshness(ctx)
		check(t, err)
		equal(t, "operations", f.OperationsUpdatedAt.UTC(), time.Date(2026, 10, 4, 11, 58, 0, 0, time.UTC))
		equal(t, "disruptions", f.Disruptions, 2)
		equal(t, "schedules", f.SchedulesUpdatedAt != nil, true)
	})
}

// TestLiveTrainsSortByDelay runs the delay sort over rows read from PostgreSQL, where a NULL delay
// column and an unconfirmed stop must not be confused. The service has the real clock here, so the
// rows are relative to now; the seeded operations are too old to count as active.
func TestLiveTrainsSortByDelay(t *testing.T) {
	repo := setup(t)
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, os.Getenv("POCIAG_TEST_DATABASE_URL"))
	check(t, err)
	t.Cleanup(pool.Close)

	now := time.Now().UTC()
	for _, run := range []struct {
		id        int64
		delay     *int
		confirmed bool
	}{
		{200, nil, false}, // unknown: no confirmed stop
		{201, ptr(5), true},
		{202, ptr(-2), true}, // early
		{203, ptr(30), true},
		{204, ptr(5), true},
		{205, nil, true}, // confirmed with NULL delay columns: on time
		{206, nil, false},
	} {
		_, err := pool.Exec(ctx, `INSERT INTO trains (id, schedule_id, order_id, operating_dates) VALUES ($1, 2026, $2, '{}')`, run.id, run.id)
		check(t, err)
		_, err = pool.Exec(ctx, `INSERT INTO operations (id, train_id, operating_date, status, updated_at) VALUES ($1, $2, $3, 'P', $4)`,
			run.id, run.id, position.OperatingDates(now)[0], now.Add(-time.Minute))
		check(t, err)
		_, err = pool.Exec(ctx, `INSERT INTO operation_stops (operation_id, seq, station_id, planned_departure, departure_delay, is_confirmed, is_cancelled)
			VALUES ($1, 1, 1, $2, $3, $4, false)`, run.id, now.Add(-30*time.Minute), run.delay, run.confirmed)
		check(t, err)
		_, err = pool.Exec(ctx, `INSERT INTO operation_stops (operation_id, seq, station_id, planned_arrival, is_confirmed, is_cancelled)
			VALUES ($1, 2, 4, $2, false, false)`, run.id, now.Add(time.Hour))
		check(t, err)
	}

	list := func(sortBy string, limit, offset int) ([]int64, []*int) {
		t.Helper()
		resp, err := service.New(repo, nil).LiveTrains(ctx, nil, sortBy, limit, offset)
		check(t, err)
		equal(t, "total", resp.Pagination.Total, 7)
		ids, delays := make([]int64, 0, len(resp.Data)), make([]*int, 0, len(resp.Data))
		for _, train := range resp.Data {
			ids = append(ids, train.OperationID)
			delays = append(delays, train.DelayMinutes)
		}
		return ids, delays
	}

	ids, _ := list("", 100, 0)
	equal(t, "default order", ids, []int64{200, 201, 202, 203, 204, 205, 206})
	ids, delays := list(service.SortDelay, 100, 0)
	equal(t, "by delay", ids, []int64{203, 201, 204, 205, 202, 200, 206})
	equal(t, "delays", delays, []*int{ptr(30), ptr(5), ptr(5), ptr(0), ptr(-2), nil, nil})
	ids, _ = list(service.SortDelay, 2, 2)
	equal(t, "page", ids, []int64{204, 205})
}

// Popularity is cached per repository, so the stations are inserted before the first search.
func TestSearchStationsRanksBusierStationsFirst(t *testing.T) {
	repo := setup(t)
	ctx := context.Background()
	// Short: one stop of a regional train running on 3 upcoming dates (3 stops), and stops of an IC train that only ran in the past; Busy: two stops of a one-day IC train.
	execSQL(ctx, t, `
		INSERT INTO stations (id, name, city, latitude, longitude) VALUES
		    (30, 'Zeta Short', NULL, 50.0, 20.0), (31, 'Zeta Busy Station', NULL, 50.1, 20.1),
		    (32, 'ZETA -', 'Zeta', NULL, NULL), (33, 'Alpha Zeta', NULL, NULL, NULL);
		INSERT INTO trains (id, schedule_id, order_id, category, operating_dates) VALUES
		    (30, 2026, 300, 'IC', ARRAY[current_date]), (31, 2026, 301, 'R', ARRAY[current_date, current_date + 1, current_date + 2]),
		    (32, 2026, 302, 'IC', ARRAY[current_date - 30, current_date - 29]); -- past dates do not count
		INSERT INTO schedule_stops (train_id, seq, station_id, arrival, departure) VALUES
		    (30, 1, 31, NULL, '08:00'), (30, 2, 31, '09:00', '09:01'), (31, 1, 30, NULL, '08:00'),
		    (31, 2, 33, '10:00', '10:01'), (31, 3, 33, '11:00', NULL), (31, 4, 33, '12:00', NULL),
		    (32, 1, 30, NULL, '08:00'), (32, 2, 30, '09:00', '09:01'), (32, 3, 30, '10:00', NULL);`)
	stations, err := repo.SearchStations(ctx, "ZETA", 10) // case-insensitive
	check(t, err)
	names := []string{}
	for _, st := range stations {
		names = append(names, st.Name)
	}
	// Name prefix first, then long-distance stops before any number of regional ones; the city
	// pseudo-station is not offered.
	equal(t, "names", names, []string{"Zeta Busy Station", "Zeta Short", "Alpha Zeta"})

	mapped, err := repo.ListMappedStations(ctx)
	check(t, err)
	order := map[int]int{}
	for i, st := range mapped {
		order[st.ID] = i
	}
	equal(t, "mapped: busier station first", order[31] < order[30], true)
}

// A wildcard in user text is a literal character, and a trailing backslash is not an error.
func TestSearchTreatsLikeWildcardsLiterally(t *testing.T) {
	repo := setup(t)
	ctx := context.Background()
	date := time.Date(2026, 10, 7, 0, 0, 0, 0, time.UTC)
	execSQL(ctx, t, `
		INSERT INTO stations (id, name, city) VALUES
		    (20, '50% Junction', '100%'),
		    (21, 'Under_score', 'A_B'),
		    (22, 'Back\slash', 'C\D'),
		    (23, 'Underxscore', 'AxB');
		INSERT INTO trains (id, schedule_id, order_id, operating_dates) VALUES (20, 2026, 200, '{2026-10-07}');
		INSERT INTO schedule_stops (train_id, seq, station_id, arrival, departure) VALUES
		    (20, 1, 20, NULL, '08:00'),
		    (20, 2, 21, '09:00', '09:01'),
		    (20, 3, 23, '10:00', '10:01'),
		    (20, 4, 22, '11:00', NULL);`)

	for query, want := range map[string][]string{
		"__":       {},
		"%%":       {},
		"%":        {"50% Junction"},
		"_":        {"Under_score"},
		"r_s":      {"Under_score"},
		"Under_":   {"Under_score"},
		`k\s`:      {`Back\slash`},
		`\`:        {`Back\slash`},
		"Underx":   {"Underxscore"},
		"100%":     {"50% Junction"},
		"Warsz_wa": {},
	} {
		stations, err := repo.SearchStations(ctx, query, 10)
		check(t, err)
		names := []string{}
		for _, st := range stations {
			names = append(names, st.Name)
		}
		equal(t, "stations matching "+query, names, want)
	}

	for name, want := range map[string]string{
		"Under_":      "Under_score", // name prefix
		"A_B":         "Under_score", // city
		`Back\`:       `Back\slash`,
		`C\D`:         `Back\slash`,
		"Under":       "Under_score", // earliest of the two literal-prefix matches
		"Warsz%":      "",
		"%":           "",
		"_nder_score": "",
		`Back\slash\`: "",
	} {
		// The connection runs from the first stop to whichever later stop the name selects.
		found, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date, From: service.Place{StationID: 20}, To: service.Place{Name: name},
		})
		check(t, err)
		got := ""
		if len(found) > 0 {
			got = found[0].To.StationName
		}
		equal(t, "to "+name, got, want)

		reverse, err := repo.SearchConnections(ctx, service.ConnectionQuery{
			Date: date, From: service.Place{Name: name}, To: service.Place{StationID: 22},
		})
		check(t, err)
		// Back\slash is the terminus, so it never matches as an origin of this train.
		wantOrigin := want
		if wantOrigin == `Back\slash` {
			wantOrigin = ""
		}
		gotOrigin := ""
		if len(reverse) > 0 {
			gotOrigin = reverse[0].From.StationName
		}
		equal(t, "from "+name, gotOrigin, wantOrigin)
	}
}

func TestDayStatisticsPopulation(t *testing.T) {
	repo := setup(t)
	ctx := context.Background()
	execSQL(ctx, t, `
		INSERT INTO trains (id, schedule_id, order_id) SELECT g, 2026, 1000 + g FROM generate_series(30, 37) g;
		INSERT INTO operations (id, train_id, operating_date, status, updated_at) VALUES
		    (300, 30, '2026-10-06', 'P', '2026-10-06T11:58:00Z'), -- moving, confirmed 3 late
		    (301, 31, '2026-10-06', 'P', '2026-10-06T11:58:00Z'), -- moving, confirmed 12 late
		    (302, 32, '2026-10-06', 'P', '2026-10-06T11:58:00Z'), -- moving, no stop confirmed yet
		    (303, 33, '2026-10-06', 'P', '2026-10-06T11:58:00Z'), -- moving, confirmed without delay minutes
		    (304, 34, '2026-10-06', 'P', '2026-10-06T08:00:00Z'), -- stale, confirmed 60 late
		    (305, 35, '2026-10-06', 'C', '2026-10-06T08:00:00Z'), -- finished long ago, confirmed 2 late
		    (306, 36, '2026-10-06', 'S', '2026-10-06T11:58:00Z'), -- not started
		    (307, 37, '2026-10-06', 'X', '2026-10-06T11:58:00Z'); -- cancelled
		INSERT INTO operation_stops (operation_id, seq, station_id, arrival_delay, departure_delay, is_confirmed) VALUES
		    (300, 1, 1, NULL, 3, true),
		    (300, 2, 2, 90, NULL, false), -- an unconfirmed forecast does not count
		    (301, 1, 1, 12, 7, true),
		    (302, 1, 1, NULL, 30, false),
		    (303, 1, 1, NULL, NULL, true),
		    (304, 1, 1, 60, NULL, true),
		    (305, 1, 1, 2, NULL, true);`)

	stats, err := repo.GetDayStatistics(ctx, time.Date(2026, 10, 6, 0, 0, 0, 0, time.UTC),
		time.Date(2026, 10, 6, 11, 43, 0, 0, time.UTC))
	check(t, err)
	equal(t, "stats", *stats, service.DayStatistics{
		Total: 8, InProgress: 4, Completed: 1, Cancelled: 1,
		Started:  5, // in progress + completed; the stale 304 is neither
		Rated:    4, // started with a confirmed stop; 302 has nothing confirmed, so no known delay
		OnTime:   3, // 300, 303, 305; 301 is late
		AvgDelay: ptr((3.0 + 12.0 + 2.0) / 3),
	})
	equal(t, "started is in progress + completed", stats.Started, stats.InProgress+stats.Completed)
}

// recordSpans routes the global tracer, which repository.New picks up, to a span recorder.
func recordSpans(t *testing.T) *tracetest.SpanRecorder {
	t.Helper()
	recorder := tracetest.NewSpanRecorder()
	previous := otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder)))
	t.Cleanup(func() { otel.SetTracerProvider(previous) })
	return recorder
}

// Needs no database: every call on a closed pool fails.
func TestFailedQueriesMarkTheirSpans(t *testing.T) {
	recorder := recordSpans(t)
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, "postgres://nobody@127.0.0.1:1/none?connect_timeout=1")
	check(t, err)
	pool.Close()
	repo := repository.New(pool)
	day := time.Date(2026, 10, 4, 0, 0, 0, 0, time.UTC)

	for name, call := range map[string]func() error{
		"db.ping":            func() error { return repo.Ping(ctx) },
		"db.stations.search": func() error { _, err := repo.SearchStations(ctx, "Wa", 1); return err },
		"db.stations.mapped": func() error { _, err := repo.ListMappedStations(ctx); return err },
		"db.stations.get":    func() error { _, err := repo.GetStation(ctx, 1); return err },
		"db.station_board.query": func() error {
			_, err := repo.ListBoardStops(ctx, 1, day, day)
			return err
		},
		"db.operations.latest_snapshot": func() error { _, err := repo.LatestSnapshot(ctx); return err },
		"db.operations.active": func() error {
			_, err := repo.ListActiveRuns(ctx, day, day, []time.Time{day})
			return err
		},
		"db.operations.get": func() error { _, err := repo.GetRun(ctx, 1); return err },
		"db.schedules.search": func() error {
			_, err := repo.SearchConnections(ctx, service.ConnectionQuery{Date: day})
			return err
		},
		"db.schedules.get":    func() error { _, err := repo.GetTrainSchedule(ctx, 1); return err },
		"db.disruptions.list": func() error { _, _, err := repo.ListDisruptions(ctx, 1, 0); return err },
		"db.operations.statistics": func() error {
			_, err := repo.GetDayStatistics(ctx, day, day)
			return err
		},
		"db.freshness": func() error { _, err := repo.GetFreshness(ctx); return err },
	} {
		if err := call(); err == nil {
			t.Errorf("%s: want an error from a closed pool", name)
		}
		spans := recorder.Ended()
		span := spans[len(spans)-1]
		equal(t, "span name", span.Name(), name)
		equal(t, name+" status", span.Status().Code, codes.Error)
		events := span.Events()
		if len(events) != 1 || events[0].Name != "exception" {
			t.Errorf("%s: events = %v, want one recorded exception", name, events)
		}
	}
}

// A missing row is a result the caller maps to 404, not a failed query.
func TestMissingRowLeavesSpanHealthy(t *testing.T) {
	recorder := recordSpans(t)
	repo := setup(t)
	ctx := context.Background()

	for name, call := range map[string]func() error{
		"db.stations.get":   func() error { _, err := repo.GetStation(ctx, 99); return err },
		"db.operations.get": func() error { _, err := repo.GetRun(ctx, 999); return err },
		"db.schedules.get":  func() error { _, err := repo.GetTrainSchedule(ctx, 999); return err },
	} {
		equal(t, name+" not found", errors.Is(call(), service.ErrNotFound), true)
		spans := recorder.Ended()
		span := spans[len(spans)-1]
		equal(t, "span name", span.Name(), name)
		equal(t, name+" status", span.Status().Code, codes.Unset)
		equal(t, name+" events", len(span.Events()), 0)
	}
}

func execSQL(ctx context.Context, t *testing.T, sql string) {
	t.Helper()
	pool, err := pgxpool.New(ctx, os.Getenv("POCIAG_TEST_DATABASE_URL"))
	check(t, err)
	defer pool.Close()
	if _, err := pool.Exec(ctx, sql); err != nil {
		t.Fatal(err)
	}
}

func ptr[T any](v T) *T { return &v }

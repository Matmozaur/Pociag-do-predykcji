---
name: contract-change
description: Change a service contract spec-first, meaning specs/openapi/api.yml (api to frontend) or specs/openapi/predictor.yml (api to predictor), then every implementation of it in the same change. Use when adding or changing an endpoint, parameter, response field or error status.
argument-hint: "<what changes>"
---

# Contract change: $ARGUMENTS

The specs are the source of truth. Change only what the task asks for: no extra fields or
endpoints "while you're there".

## 1. Spec first

Edit the spec. Match its existing naming, nullability and error responses (400 invalid
parameter, 404 not found, 503 prediction unavailable). Show the spec diff before writing code
unless the user already gave the exact shape.

## 2. Implement down the chain

**`specs/openapi/api.yml`**, served by the Go api to the frontend:

1. `services/go/api/internal/model`: response structs, JSON names exactly as in the spec.
2. `internal/repository`: SQL, only if new data is needed. A schema change goes through
   `/new-migration`.
3. `internal/service`: view building, with tests via `service/servicetest`.
4. `internal/handler`: route, parameter validation, error mapping, with tests.
5. `services/frontend/src/lib/api.ts`: the `interface` and the `api` method, then the UI that
   uses it (loading and error states).

**`specs/openapi/predictor.yml`**, served by the predictor to the Go api:

1. `services/python/predictor/src/pociag_predictor/app.py` (and `model.py`), with `tests/test_app.py`.
2. `services/go/api/internal/prediction/client.go`, which validates every answer. Update the
   validation, or the api will turn the new response into 503s.
3. If the frontend sees the change, continue with the `api.yml` chain above.

## 3. Check the chain agrees

Grep each new or renamed field across the spec, `internal/model`, `api.ts` (or `app.py` and
`client.go`): every name, type and nullability must match. Then run `/verify`, plus
`/browser-check` when the UI changed.

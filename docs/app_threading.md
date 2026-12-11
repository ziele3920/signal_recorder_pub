# Application Threading & Process Model

This document describes every thread and process in Signal Recorder, the
channels that connect them, and the rules that keep cross-boundary access safe.
It is illustrated by two diagrams generated from
[app_threading.puml](app_threading.puml): the **concurrency map**
([app_threading.svg](app_threading.svg)) and the **crash → recycle sequence**
([app_threading_recovery.svg](app_threading_recovery.svg)). It complements
[gui_architecture.md](gui_architecture.md) (GUI internals) and
[architecture.puml](architecture.svg) (layer diagram).

> Regenerate the SVGs after editing the `.puml` with:
> `java -jar plantuml.jar -tsvg docs/app_threading.puml` (PlantUML names the
> outputs by diagram title; rename them to `app_threading.svg` and
> `app_threading_recovery.svg`).

## Why this is non-trivial

The app does three things that each introduce concurrency:

1. **A responsive Qt GUI** — long device operations must not block the UI, so
   the orchestrator API is `async` and runs on a `qasync` event loop fused with
   the Qt loop.
2. **Continuous acquisition + persistence** — every device stream is drained and
   written to CSV by its own daemon thread, independently of the GUI.
3. **Process isolation for robustness** — each device's real plugin (and its
   driver DLLs) runs in a **separate worker process**, because a native driver
   crash (e.g. the Open Layers / DT9800 access violation on USB removal) cannot
   be caught in-process — it can only be *survived* across a process boundary.

So the runtime is split across **one main process** and **N worker processes**
(one per device), each containing several threads.

## Process & thread inventory

### Main / GUI process

| Thread | Name | Role | Created by |
| --- | --- | --- | --- |
| GUI / event loop | `MainThread` | PyQt6 widgets **and** the `qasync` asyncio loop. All orchestrator coroutines (`connect_all`, `start_recording`, restore tasks) run here. | [app.py](../src/gui/app.py) |
| RPC executor | `asyncio` default `ThreadPoolExecutor` | Runs the **blocking** pipe `send`/`recv` of each proxy RPC (`await asyncio.to_thread(self._rpc, …)`) so the event loop never blocks. | `DeviceProxy._rpc_async` |
| Recording | `Rec-<device>/<stream>` (one per stream) | Drains the proxy's **local** `stream.data_queue`, batches and writes the CSV, emits preview batches. | [recording_controller.py](../src/backend/recording_controller.py) |
| Markers | `Markers-<device>/<stream>` (one per marker stream) | Writes each marker of a marker stream to the markers CSV and reports it (`on_device_marker`). | [recording_controller.py](../src/backend/recording_controller.py) |
| Health monitor | `HealthMonitor` (one) | Checks each stream's sample count several times per stall timeout (the device's health check interval, ≥ 3 sample periods; at most every 0.5 s); fires stalled/recovered and rate low/ok events. | [device_health_monitor.py](../src/backend/device_health_monitor.py) |
| Sample pump | `Pump-<device>` (one per device) | Drains the cross-process **data queue** from the worker and pushes rows into the proxy's local stream queues, incrementing sample counters. Also detects worker death. | [device_proxy.py](../src/backend/device_proxy.py) |
| Log listener | `QueueListener` (one) | Drains the cross-process **log queue** and re-emits worker records through the parent's file/console/popup handlers. | `start_log_listener` in [logging_setup.py](../src/logging_setup.py) |

### Device worker process (one per device)

| Thread | Name | Role | Created by |
| --- | --- | --- | --- |
| Host / event loop | `MainThread` | `asyncio.run(host.serve())`; reads control RPCs and drives the real plugin's `async` lifecycle. | `run_device_host` in [device_host.py](../src/backend/device_host.py) |
| RPC + driver executor | `asyncio` default `ThreadPoolExecutor` | Blocking `conn.recv` and the plugin's own `asyncio.to_thread` driver calls (e.g. DT9800 `_connect_sync`). | host serve loop / plugin |
| Acquisition | plugin-specific (e.g. `_reader_loop`, `_playback_loop`, BLE callbacks) | Produces samples and pushes them onto the **in-worker** `stream.data_queue`. | the device plugin |
| Host pump | `HostPump` (one) | Drains the in-worker stream queues, batches rows and sends `(stream, rows)` to the parent over the data queue. | [device_host.py](../src/backend/device_host.py) |

> `multiprocessing.Queue` also runs an internal **feeder thread** on the sending
> side of each queue; it is an implementation detail and not application code.

## The three cross-process channels

Each worker is connected to the parent by exactly three primitives, created in
`DeviceProxy._spawn_worker` from a `spawn` context:

| Channel | Type | Direction | Payload |
| --- | --- | --- | --- |
| **Control** | duplex `Pipe` | parent ⇄ worker | RPC `(request_id, verb, args)` → reply `(request_id, ok, payload)` (a dict payload also carries `notices`, the plugin's pending messages for the user); one request outstanding at a time, guarded by `DeviceProxy._pipe_lock`; a reply with another id (late, to an earlier request) is dropped. Verbs in [device_ipc.py](../src/backend/device_ipc.py). |
| **Data** | `Queue` | worker → parent | `(stream_name, SampleBlock)` messages: whatever the stream queued since the last flush (every 50 ms, or at 1000 queue items), sample dicts and blocks joined into one block — one pickle instead of one per sample. If a stream's samples don't form one numeric table (e.g. different numbers of values), the items go as a list, as queued (warned once per stream). A change of the device's battery report goes as `(DEVICE_STATUS, {"battery": …})` (checked at each flush). Constants in [device_ipc.py](../src/backend/device_ipc.py). |
| **Log** | `Queue` | worker → parent | `logging.LogRecord`s (via `QueueHandler`); the parent re-dispatches them. |

A device is rebuilt inside the worker from a picklable
[`DeviceSpec`](../src/backend/device_ipc.py) (`directory_name, class_name,
device_name, init_kwargs, enabled_streams`) using the same
`PluginsManager.load_device_plugin` as before — **plugins are unchanged and never
know they run in a subprocess.**

## Data path (acquisition → plot/CSV)

```
plugin acquisition thread  ──►  in-worker stream.data_queue
        (worker)
HostPump thread            ──►  Data Queue (mp)        [process boundary]
        (worker)
Pump-<device> thread       ──►  proxy local stream.data_queue (one item per block)
        (main)                   + sample_count += samples in the block
Rec-<device>/<stream> thread ─► CSV file  (+ preview batch callback)
        (main)                   waits on the queue, then takes everything queued at once
preview callback ─► orchestrator ─► OrchestratorBridge.preview_samples (Qt signal)
        ─► GUI MainThread ─► live plot
```

The proxy's **local** `DeviceStream` objects are the ones the recording threads
and health monitor see, so `RecordingController` and `DeviceHealthMonitor`
required **no changes** for process isolation.

## Control path (device lifecycle)

GUI action → orchestrator coroutine (GUI thread loop) → `DevicesController`
fan-out (`asyncio.gather`) → `DeviceProxy.<lifecycle>()` → `await
asyncio.to_thread(self._rpc, …)` (RPC executor thread) → Control Pipe → worker
`MainThread` serve loop → real plugin method. Replies travel back the same way.
After `connect`/`start_data_reading` the worker returns stream metadata
(channels, rate) which the proxy uses to create/refresh its local streams.

## Health monitoring & auto-restore (crash isolation)

Two independent signals trigger recovery, both funnelling into one deduplicated
restore task:

- **Soft stall** — `HealthMonitor` (main) sees a stream's sample count stop
  rising and calls `orchestrator._handle_device_stalled`.
- **Hard crash** — a native fault kills the worker; the `Pump-<device>` thread
  sees `proc.is_alive() == False`, stops, and the now-frozen counters trip the
  same stall detection.

Because the stall callback fires on the `HealthMonitor` thread but the restore
must run on the GUI event loop, the orchestrator hops threads with
`event_loop.call_soon_threadsafe(...)` to `create_task` the restore coroutine
`_restore_until_recovered`. That loop, per device (deduplicated), calls
`DevicesController.attempt_device_restore` for one mechanical reconnect attempt:

1. If the worker is **alive** → ask it for one in-worker `restore_connection()`
   (cheap path for recoverable stalls). Result: `"soft"`.
2. Otherwise → **recycle the process**: terminate the worker, spawn a fresh one,
   and replay `connect → calibrate? → start_reading`. A new process cannot
   inherit corrupted driver state or a prior crash — this is the isolation
   guarantee. Result: `"recycle"` (None if both failed).

After each attempt the orchestrator waits for the `HealthMonitor` to report the
device's streams healthy again (sample counts rising); a reconnect call reporting
success is **not** treated as recovery. It keeps retrying until recovery is
confirmed (or recording stops). If the attempt was a `"soft"` restore that
reported success but no data came back (e.g. a driver stuck in a bad state), the
next attempt is called with `force_recycle=True` and skips step 1, so such a
device always gets a fresh process. (A soft restore that *fails* already falls
back to step 2 within the same attempt.)

Restore tasks are tracked by the orchestrator (`_restore_tasks`). `stop_recording` and
`disconnect_all` first cancel them and wait until they have ended (`_cancel_restores`), and no
restore is scheduled once recording is no longer active, so a restore can never start a device
again after **Stop**. Every lifecycle call on a device (fan-out operations and restore attempts)
holds that device's `asyncio.Lock` in `DevicesController`, so they never interleave; cancelling
an attempt releases the lock at once. A worker RPC whose caller gives up (the cancelled restore,
or **Cancel** during start-up) ends the worker right away (`DeviceProxy._rpc_async`), so Stop
and Cancel never wait for a long call; the device then counts as disconnected.

Sample counters are **never reset** on the proxy's local streams, so they stay
monotonic across a recycle and the health monitor reports a clean recovery.

## Logging across the boundary

- The **parent** owns the only `RotatingFileHandler` (file handlers are not
  multiprocess-safe), the console handler, and the `GuiLogHandler` popup bridge.
- Each **worker** routes its root logger to a `QueueHandler` over the log queue;
  records carry a `<device-name>/<threadName>` label so their origin is clear.
- The parent's `QueueListener` thread re-emits worker records through the
  parent's handlers, so worker `ERROR`s pop a GUI dialog just like local ones.
- **`faulthandler`** is armed in every process (`logs/faulthandler.log`), the
  one tool that can capture a native crash — which bypasses `sys.excepthook`,
  `threading.excepthook`, and the asyncio handler entirely.

## Thread-safety rules (invariants)

- **Backend → GUI only via Qt signals.** Backend callbacks fire on non-GUI
  threads; `OrchestratorBridge` and `LogSignalEmitter` marshal them onto the GUI
  thread. Never touch a widget from a backend/worker thread.
- **GUI slots fed by signals are wrapped in `@gui_safe`** — an unhandled
  exception escaping a PyQt6 slot aborts the whole process; the guard logs it
  instead.
- **Fire-and-forget tasks go through `MainWindow._spawn`**, which attaches a
  done-callback that logs exceptions (a bare `create_task` would swallow them).
- **Teardown never blocks the event loop** (the GUI shares it): the health monitor
  waits on an `Event` that `stop_monitoring` sets, so it stops at once instead of
  finishing its interval; the recording controller's start/stop (files, thread
  joins), the proxies' pump stops and worker terminations run via
  `asyncio.to_thread`; from the loop, dispose with `await orchestrator.dispose_async()`,
  which ends all still-running workers in parallel (one shared grace period).
- **One lifecycle call per device at a time**, serialized by the device's lock in
  `DevicesController`; stop/disconnect cancel restore tasks first.
- **One RPC outstanding per worker**, serialized by `DeviceProxy._pipe_lock`;
  RPC always runs via `asyncio.to_thread` so the event loop stays responsive.
- **Every RPC has a deadline declared by the plugin** (`BaseDevice.call_timeouts(config)`,
  e.g. `SpectrumC23Sdk` adds its `calibration_timeout` to `calibrate`).
  A worker that misses it, or whose call is abandoned, is ended, because it is still busy
  with a call whose outcome is unknown; a later connect starts a fresh worker.
- **Disposing ends live workers gracefully**: `DeviceProxy.shutdown_worker` sends
  `SHUTDOWN` (the plugin disconnects) and waits up to `SHUTDOWN_GRACE_S` (3 s) before ending
  the worker; with a call still in flight it ends the worker at once.
- **Cross-process timestamps** are generated in the worker (where acquisition
  happens) in the `pylsl.local_clock()` domain, which is host-consistent across
  processes, preserving multi-device alignment.
- **Worker processes are daemonic** and explicitly terminated on
  stop/disconnect/`closeEvent`, so they never outlive the GUI. (Daemonic
  processes cannot spawn their own *multiprocessing* children; ordinary
  subprocesses are fine.)
- **A worker's helper processes die with it.** On Windows each worker is put in
  its own kill-on-close Job Object right after it starts
  ([process_job.py](../src/backend/process_job.py)); its subprocesses (the
  OpenMuse streamer) belong to the job.
  Processes that break away at creation — from a Microsoft Store Python, any
  executable outside its package, e.g. a venv's `Scripts\python.exe` —
  are adopted into it every 2 s while an RPC is waiting for its reply, after
  each RPC, and every 2 s while streaming (`DeviceProxy._adopt_worker_descendants`). Ending a worker kills
  the job, and if the app itself dies Windows closes the job, so no helper can
  outlive its worker, e.g. keeping a Muse's Bluetooth link busy after a worker
  crash.

## Source map

| Concern | File |
| --- | --- |
| Boot loop, excepthooks, faulthandler wiring | [app.py](../src/gui/app.py), [logging_setup.py](../src/logging_setup.py) |
| Backend→GUI signal bridges | [orchestrator_bridge.py](../src/gui/bridge/orchestrator_bridge.py), [log_bridge.py](../src/gui/bridge/log_bridge.py) |
| Orchestration & restore scheduling | [recording_orchestrator.py](../src/backend/recording_orchestrator.py) |
| Fan-out, recycle restore, log listener | [devices_controller.py](../src/backend/devices_controller.py) |
| Process isolation (parent side) | [device_proxy.py](../src/backend/device_proxy.py) |
| Process isolation (worker side) | [device_host.py](../src/backend/device_host.py) |
| IPC contract | [device_ipc.py](../src/backend/device_ipc.py) |
| Persistence threads | [recording_controller.py](../src/backend/recording_controller.py) |
| Health threads | [device_health_monitor.py](../src/backend/device_health_monitor.py) |

"""Central logging configuration and global exception hooks.

Pure standard-library: this module must not import Qt so the backend can import
it without pulling in the GUI. The Qt log->popup bridge lives in
``src/gui/bridge/log_bridge.py``.

The standard ``logging`` file/stream handlers lock internally, so logging from
the GUI thread and the backend daemon threads (recording, health monitor) is
safe without a QueueHandler. Every record carries ``%(threadName)s`` so backend
threads are identifiable in the log.
"""

import faulthandler
import logging
import logging.handlers
import os
import sys
import threading

_LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"

_configured = False

# Kept at module scope so the file object backing faulthandler is never closed
# by garbage collection while the handler is armed.
_fault_file = None


def _enable_faulthandler(log_dir: str = "./logs") -> None:
    """Arm ``faulthandler`` so a native crash (access violation, segfault) dumps
    the C/Python stack of every thread to ``logs/faulthandler.log``.

    This is the only way to inspect a crash inside a device driver DLL: such a
    fault bypasses all Python exception machinery (``sys.excepthook`` etc.), so
    nothing else can capture it. Idempotent; safe to call in every process.
    """
    global _fault_file
    if _fault_file is not None:
        return
    try:
        os.makedirs(log_dir, exist_ok=True)
        _fault_file = open(
            os.path.join(log_dir, "faulthandler.log"), "a", encoding="utf-8"
        )
        faulthandler.enable(file=_fault_file, all_threads=True)
    except Exception:
        logging.getLogger(__name__).warning(
            "Could not enable faulthandler", exc_info=True
        )


def configure_logging(level: int = logging.INFO, log_dir: str = "./logs",
                      file_name: str = "signal_recorder.log") -> str:
    """Configure root logging with a rotating file handler plus console output.

    Idempotent: calling more than once is a no-op after the first call.
    Each app has its own ``file_name`` (the viewer: ``signal_viewer.log``).

    Returns the path of the active log file.
    """
    global _configured
    log_path = os.path.join(log_dir, file_name)
    if _configured:
        return log_path

    os.makedirs(log_dir, exist_ok=True)

    formatter = logging.Formatter(_LOG_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    _enable_faulthandler(log_dir)

    _configured = True
    logging.getLogger(__name__).info("Logging configured -> %s", log_path)
    return log_path


class _LabelFilter(logging.Filter):
    """Prefix every record's thread name with a label (e.g. the device name).

    Worker-process records are merged into the parent's log; this keeps their
    origin identifiable in the ``[%(threadName)s]`` field.
    """

    def __init__(self, label: str):
        super().__init__()
        self.label = label

    def filter(self, record: logging.LogRecord) -> bool:
        record.threadName = f"{self.label}/{record.threadName}"
        return True


def configure_worker_logging(log_queue, level: int = logging.INFO, label: str = "worker") -> None:
    """Configure logging inside a device worker process.

    Records are not written to disk here (a ``RotatingFileHandler`` is not
    multiprocess-safe); they are forwarded to the parent over ``log_queue`` and
    re-emitted through the parent's handlers by :func:`start_log_listener`.
    Also arms ``faulthandler`` so a native crash in this worker is captured.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)

    queue_handler = logging.handlers.QueueHandler(log_queue)
    queue_handler.addFilter(_LabelFilter(label))
    root.addHandler(queue_handler)
    root.setLevel(level)

    _enable_faulthandler()


def start_log_listener(log_queue) -> "logging.handlers.QueueListener":
    """Drain worker log records from ``log_queue`` into the parent's handlers.

    Snapshots the root logger's current handlers, so call this after the file,
    console and GUI-popup handlers are installed. Returns a started listener;
    call ``.stop()`` to shut it down.
    """
    root = logging.getLogger()
    listener = logging.handlers.QueueListener(
        log_queue, *root.handlers, respect_handler_level=True
    )
    listener.start()
    return listener


def install_excepthooks() -> None:
    """Route uncaught exceptions from every thread into the log.

    - ``sys.excepthook`` captures exceptions on the main thread. PyQt6 invokes
      this when an exception escapes a slot before it aborts the process, so
      this is what finally turns a silent crash into a real traceback.
    - ``threading.excepthook`` captures exceptions that kill a daemon thread
      (recording / health monitor), which would otherwise vanish silently.
    """
    logger = logging.getLogger("uncaught")

    def _sys_excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Uncaught exception on main thread",
            exc_info=(exc_type, exc_value, exc_tb),
        )

    def _threading_excepthook(args: "threading.ExceptHookArgs"):
        if issubclass(args.exc_type, SystemExit):
            return
        thread_name = args.thread.name if args.thread else "unknown"
        logger.critical(
            "Uncaught exception in thread %s",
            thread_name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _threading_excepthook


def handle_async_exception(loop, context: dict) -> None:
    """asyncio exception handler: log unhandled task/callback exceptions.

    Register with ``loop.set_exception_handler(handle_async_exception)``.
    """
    logger = logging.getLogger("asyncio")
    message = context.get("message", "Unhandled exception in event loop")
    exception = context.get("exception")
    if exception is not None:
        logger.error(message, exc_info=exception)
    else:
        logger.error("%s | context=%r", message, context)

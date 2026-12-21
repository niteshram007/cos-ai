from __future__ import annotations

from celery import Celery
from celery.signals import worker_process_init
from kombu import Queue

from app.core.config import get_settings
from app.core.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level)

celery_app = Celery(
    "cos",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)

QUEUES = ("webhooks", "ingestion", "enrichment", "embedding", "agent", "maintenance")

celery_app.conf.update(
    task_queues=[Queue(q) for q in QUEUES],
    task_default_queue="ingestion",
    task_routes={
        "graph.process_notification": {"queue": "webhooks"},
        "graph.lifecycle": {"queue": "webhooks"},
        "graph.renew_subscriptions": {"queue": "maintenance"},
        "sync.delta_all": {"queue": "maintenance"},
        "sync.run": {"queue": "ingestion"},
        "sources.connect": {"queue": "ingestion"},
        "sources.channel_subscribe": {"queue": "ingestion"},
        "graph.unsubscribe": {"queue": "maintenance"},
        "ingest.embed": {"queue": "embedding"},
        "intel.process_items": {"queue": "enrichment"},
        "intel.digest": {"queue": "agent"},
        "intel.prep": {"queue": "agent"},
        "intel.prep_upcoming": {"queue": "maintenance"},
        "intel.digest_sweep": {"queue": "maintenance"},
        "intel.daily_briefs": {"queue": "agent"},
        "actions.expire_approvals": {"queue": "maintenance"},
        "maintenance.retention": {"queue": "maintenance"},
        "admin.allowance_alert": {"queue": "maintenance"},
        "admin.budget_check": {"queue": "maintenance"},
        "tasks.run": {"queue": "agent"},
        # Speech-to-text runs only in the transcriber service (heavy, one at a time).
        "recordings.transcribe": {"queue": "transcribe"},
        "recordings.transcribe_live": {"queue": "transcribe"},
        "recordings.refine": {"queue": "transcribe"},
        "recordings.catch_up": {"queue": "transcribe"},
        "recordings.sweep": {"queue": "maintenance"},
        "recordings.purge_audio": {"queue": "maintenance"},
        "reports.weekly_due": {"queue": "agent"},
        "followthrough.run": {"queue": "agent"},
        "mind.pulse": {"queue": "agent"},
        "mind.reflect": {"queue": "agent"},
        # Short voice clips: their own small worker, so a long recording never delays them.
        "voice.transcribe": {"queue": "voice"},
        "webhooks.dispatch": {"queue": "maintenance"},
    },
    task_acks_late=True,  # redeliver if a worker dies mid-task; tasks must be idempotent
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=15 * 60,
    task_soft_time_limit=14 * 60,
    # Redis hands an unacknowledged task out again after this long. Transcription is acknowledged
    # late and may run up to TRANSCRIBE_TIME_LIMIT (3 h), so this must be longer than that.
    broker_transport_options={"visibility_timeout": 4 * 60 * 60},
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    beat_schedule={
        "renew-graph-subscriptions": {"task": "graph.renew_subscriptions", "schedule": 15 * 60},
        "delta-sync-all": {
            "task": "sync.delta_all",
            "schedule": settings.delta_sync_interval_seconds,
        },
        "meeting-prep": {"task": "intel.prep_upcoming", "schedule": 5 * 60},
        "meeting-digest-sweep": {"task": "intel.digest_sweep", "schedule": 15 * 60},
        "daily-briefs": {"task": "intel.daily_briefs", "schedule": 10 * 60},
        # Reports (reports.due, reports.weekly_due) are retired from the product: not scheduled.
        # The tasks and /api/v1/reports stay for compatibility and on-demand use.
        "follow-through": {"task": "followthrough.run", "schedule": 30 * 60},
        "mind-pulse": {"task": "mind.pulse", "schedule": settings.mind_pulse_seconds},
        "mind-reflect": {"task": "mind.reflect", "schedule": 60 * 60},
        "expire-approvals": {"task": "actions.expire_approvals", "schedule": 15 * 60},
        "retention": {"task": "maintenance.retention", "schedule": 24 * 60 * 60},
        "ai-budget-check": {"task": "admin.budget_check", "schedule": 30 * 60},
        "recordings-sweep": {"task": "recordings.sweep", "schedule": 10 * 60},
        "recordings-purge-audio": {"task": "recordings.purge_audio", "schedule": 60 * 60},
    },
)


@worker_process_init.connect
def _start_metrics(**_: object) -> None:
    """One Prometheus endpoint per worker process (port = base + pid offset)."""
    import os

    from app.core.metrics import start_worker_metrics_server

    base = settings.worker_metrics_port
    if base:
        try:
            start_worker_metrics_server(base + os.getpid() % 100)
        except OSError:
            pass

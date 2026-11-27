from __future__ import annotations

from celery import Celery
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
        "ingest.embed": {"queue": "embedding"},
    },
    task_acks_late=True,  # redeliver if a worker dies mid-task; tasks must be idempotent
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=15 * 60,
    task_soft_time_limit=14 * 60,
    broker_transport_options={"visibility_timeout": 3600},
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    beat_schedule={
        "renew-graph-subscriptions": {"task": "graph.renew_subscriptions", "schedule": 15 * 60},
        "delta-sync-all": {"task": "sync.delta_all", "schedule": 20 * 60},
    },
)

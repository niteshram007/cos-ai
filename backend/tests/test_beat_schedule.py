"""The beat schedule: reports are no longer generated on a timer (retired from the product)."""

from app.workers.celery_app import celery_app


def test_reports_are_not_scheduled():
    tasks = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert "reports.due" not in tasks and "reports.weekly_due" not in tasks
    assert "intel.daily_briefs" in tasks and "followthrough.run" in tasks


def test_long_tasks_finish_before_the_broker_hands_them_out_again():
    """Late-acknowledged tasks running longer than the visibility timeout would run twice."""
    from app.workers.tasks import TRANSCRIBE_TIME_LIMIT

    visibility = celery_app.conf.broker_transport_options["visibility_timeout"]
    assert visibility > TRANSCRIBE_TIME_LIMIT
    for name, task in celery_app.tasks.items():
        limit = getattr(task, "time_limit", None)
        if limit and getattr(task, "acks_late", False):
            assert limit < visibility, name

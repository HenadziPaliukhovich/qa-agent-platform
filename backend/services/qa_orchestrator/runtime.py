import json
import logging
import threading
import time
from uuid import uuid4

import psycopg
from kafka import KafkaConsumer, KafkaProducer

logger = logging.getLogger("qa-orchestrator")

CONSUMER_RETRY_SECONDS = 5
# How often an idle service looks for tasks that never reached the queue.
IDLE_CHECK_SECONDS = 60
# A task that stops the service again and again must not block the queue.
MAX_ATTEMPTS = 3


def _decode_event(value: bytes | None):
    try:
        return json.loads(value.decode("utf-8")) if value else None
    except ValueError:
        return None


class OrchestratorRuntime:
    def __init__(
        self,
        *,
        kafka_bootstrap_servers: str,
        consumer_group: str,
        task_created_topic: str,
        task_status_topic: str,
        database_url: str,
        process_task_event,
    ):
        self.kafka_bootstrap_servers = kafka_bootstrap_servers
        self.consumer_group = consumer_group
        self.task_created_topic = task_created_topic
        self.task_status_topic = task_status_topic
        self.database_url = database_url
        self.process_task_event = process_task_event

        self.consumer_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.producer: KafkaProducer | None = None

    def get_conn(self):
        return psycopg.connect(self.database_url)

    def create_producer(self) -> KafkaProducer | None:
        try:
            return KafkaProducer(
                bootstrap_servers=self.kafka_bootstrap_servers,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
                key_serializer=lambda v: v.encode("utf-8") if v else None,
                api_version_auto_timeout_ms=5000,
            )
        except Exception as exc:
            logger.exception("Failed to create Kafka producer: %s", exc)
            return None

    def claim_task(self, task_id: str) -> bool:
        """Take the task for processing. False when it was cancelled, deleted or already processed."""
        with self.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update tasks set state = 'running', started_at = now(), updated_at = now(), attempts = attempts + 1
                    where task_id = %s and state = 'created'
                    """,
                    (task_id,),
                )
                claimed = cur.rowcount == 1
            conn.commit()
        return claimed

    def recover_tasks(self) -> None:
        """Queue again what a crash or a restart left behind. The database knows the state, the queue may be empty."""
        with self.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select task_id from tasks where state = 'running' and attempts >= %s", (MAX_ATTEMPTS,),
                )
                given_up = [row[0] for row in cur.fetchall()]
                cur.execute("update tasks set state = 'created' where state = 'running' and attempts < %s", (MAX_ATTEMPTS,))
                cur.execute(
                    """
                    select distinct on (t.created_at, t.task_id) t.task_id, e.payload
                    from tasks t
                    join task_events e on e.task_id = t.task_id and e.event_type = %s
                    where t.state = 'created'
                    order by t.created_at, t.task_id, e.created_at
                    """,
                    (self.task_created_topic,),
                )
                waiting = cur.fetchall()
            conn.commit()

        for task_id in given_up:
            self.publish_status(
                task_id, "failed", "qa.agent.task.failed",
                {"error": f"The service stopped {MAX_ATTEMPTS} times while this task was running"},
            )
        for task_id, event in waiting:
            # An event that is still in the queue too does no harm: only the first one can claim the task.
            self.producer.send(self.task_created_topic, key=task_id, value=event)
        self.producer.flush()
        if waiting or given_up:
            logger.info("Recovered tasks", extra={"queued_again": len(waiting), "failed": len(given_up)})

    def publish_status(self, task_id: str, state: str, event_type: str, extra: dict | None = None):
        payload = {"task_id": task_id, "state": state}
        if extra:
            payload.update(extra)

        with self.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update tasks
                    set state = %s, updated_at = now(), finished_at = case when %s then coalesce(finished_at, now()) end
                    where task_id = %s and state in ('running', %s)
                    """,
                    (state, state in ("completed", "failed"), task_id, state),
                )
                if not cur.rowcount:
                    logger.info("Task is finished, cancelled or deleted, its state is kept", extra={"task_id": task_id})
                    return
                cur.execute(
                    """
                    insert into task_events (event_id, task_id, event_type, payload)
                    values (%s, %s, %s, %s::jsonb)
                    """,
                    (f"evt-{uuid4().hex[:12]}", task_id, event_type, json.dumps(payload)),
                )
            conn.commit()

        if self.producer is not None:
            try:
                self.producer.send(event_type, key=task_id, value=payload)
                self.producer.flush()
            except Exception as exc:
                logger.exception("Failed to publish Kafka status event for %s: %s", task_id, exc)

    def create_consumer(self) -> KafkaConsumer:
        return KafkaConsumer(
            self.task_created_topic,
            bootstrap_servers=self.kafka_bootstrap_servers,
            auto_offset_reset="earliest",
            enable_auto_commit=True,
            group_id=self.consumer_group,
            value_deserializer=_decode_event,
            key_deserializer=lambda m: m.decode("utf-8") if m else None,
            consumer_timeout_ms=1000,
            api_version_auto_timeout_ms=5000,
            # One LLM task can take minutes, so do not batch several into one poll interval.
            max_poll_records=1,
            # Must stay above LLM_GATEWAY_TIMEOUT_SECONDS.
            max_poll_interval_ms=2400000,
        )

    def consume_loop(self):
        logger.info("Starting Kafka consumer loop")

        recovered = False
        while not self.stop_event.is_set():
            consumer = None
            try:
                consumer = self.create_consumer()
                if self.producer is None:
                    self.producer = self.create_producer()
                if not recovered:
                    self.recover_tasks()
                    recovered = True
                self._consume(consumer)
            except Exception as exc:
                logger.exception("The queue or the database failed, retrying in %ss: %s", CONSUMER_RETRY_SECONDS, exc)
                # The queue may have lost its messages.
                recovered = False
                self.stop_event.wait(CONSUMER_RETRY_SECONDS)
            finally:
                if consumer is not None:
                    consumer.close()

        logger.info("Kafka consumer loop stopped")

    def _consume(self, consumer: KafkaConsumer) -> None:
        checked_at = time.monotonic()
        while not self.stop_event.is_set():
            if time.monotonic() - checked_at >= IDLE_CHECK_SECONDS:
                self.recover_tasks()
                checked_at = time.monotonic()
            for message in consumer:
                if self.stop_event.is_set():
                    break
                event = message.value
                if not isinstance(event, dict):
                    logger.warning("Skipping malformed task event at offset %s", message.offset)
                    continue
                logger.info("Received task event", extra={"task_id": event.get("task_id"), "task_type": event.get("task_type")})
                # Raises only when the state of the task could not be saved. Then the loop starts again and
                # recover_tasks finds the task as soon as the database answers.
                self.process_task_event(event)
                checked_at = time.monotonic()

    def startup(self):
        self.producer = self.create_producer()
        self.stop_event.clear()

        if self.consumer_thread is None or not self.consumer_thread.is_alive():
            self.consumer_thread = threading.Thread(target=self.consume_loop, daemon=True)
            self.consumer_thread.start()

    def shutdown(self):
        self.stop_event.set()

        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=5)

        if self.producer is not None:
            try:
                self.producer.flush(timeout=5)
                self.producer.close()
            except Exception:
                logger.exception("Failed to close Kafka producer cleanly")
            finally:
                self.producer = None

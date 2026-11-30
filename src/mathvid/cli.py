import argparse
import json
import sys
import uuid


def main() -> None:
    parser = argparse.ArgumentParser(prog="mathvid", description="Generate a math explainer video")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the whole pipeline in this process, scene by scene")
    run.add_argument("prompt", help='e.g. "Why does the Pythagorean theorem hold?"')

    submit = sub.add_parser("submit", help="submit a job to the Celery workers")
    submit.add_argument("prompt")
    submit.add_argument("--no-wait", action="store_true", help="print the job id and exit")
    submit.add_argument("--timeout", type=int, default=1800, help="seconds to wait for the result")

    status = sub.add_parser("status", help="show the state or result of a submitted job")
    status.add_argument("job_id")

    args = parser.parse_args()

    if args.cmd == "run":
        from .pipeline import make_video
        make_video(args.prompt)
        return

    from celery.result import AsyncResult

    from .celery_app import app
    from .tasks import start_job

    if args.cmd == "submit":
        job_id = uuid.uuid4().hex[:8]
        start_job.apply_async((job_id, args.prompt), task_id=job_id)
        print(f"submitted job {job_id}")
        if args.no_wait:
            return
        result = AsyncResult(job_id, app=app).get(timeout=args.timeout)
        _print_result(result)
    else:
        res = AsyncResult(args.job_id, app=app)
        if res.ready():
            _print_result(res.get())
        else:
            print(f"job {args.job_id}: {res.state}")


def _print_result(result: dict) -> None:
    m = result["metrics"]
    print(f"job {result['job_id']}: {m['scenes_ok']}/{m['scenes']} scenes, "
          f"{m['first_try_ok']} first try, {m['wall_clock_s']}s, workers {m['render_workers']}")
    if result["ok"]:
        print(f"video: {result['url']}")
    else:
        print(json.dumps(m, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()

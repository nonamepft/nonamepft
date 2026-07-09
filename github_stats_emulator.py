#!/usr/bin/env python3
"""
Эмулятор статистики GitHub (график вкладов).

Создаёт коммиты с нужными датами в локальном репозитории.
После push на GitHub они отображаются в contribution graph.

Важно:
- Email в git config должен совпадать с подтверждённым email на GitHub.
- Вклад засчитывается только в репозитории, где вы автор/коллаборатор.
- Не используйте чужие репозитории без разрешения.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path


@dataclass
class DayPlan:
    day: date
    commits: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Генерирует backdated-коммиты для графика вкладов GitHub.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  # Случайная активность за последний год
  python github_stats_emulator.py --mode random --days 365

  # Каждый день по 1-4 коммита
  python github_stats_emulator.py --mode steady --days 180 --min-commits 1 --max-commits 4

  # По плану из JSON
  python github_stats_emulator.py --plan plan.json

  # Сгенерировать план, не коммитить
  python github_stats_emulator.py --mode random --days 30 --dry-run --export-plan plan.json
        """,
    )

    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Путь к git-репозиторию (по умолчанию: текущая папка)",
    )
    parser.add_argument(
        "--mode",
        choices=("random", "steady", "weekdays", "full"),
        default="random",
        help="Шаблон активности: random, steady, weekdays (пн-пт), full (каждый день)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=365,
        help="Сколько последних дней заполнить (по умолчанию: 365)",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Начало периода (YYYY-MM-DD). По умолчанию: сегодня минус --days",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="Конец периода (YYYY-MM-DD). По умолчанию: вчера",
    )
    parser.add_argument(
        "--min-commits",
        type=int,
        default=1,
        help="Минимум коммитов в активный день",
    )
    parser.add_argument(
        "--max-commits",
        type=int,
        default=5,
        help="Максимум коммитов в активный день",
    )
    parser.add_argument(
        "--activity-chance",
        type=float,
        default=0.65,
        help="Вероятность активности в день (для mode=random), 0.0-1.0",
    )
    parser.add_argument(
        "--plan",
        type=Path,
        default=None,
        help="JSON-файл с планом: [{\"date\": \"2025-01-01\", \"commits\": 3}, ...]",
    )
    parser.add_argument(
        "--export-plan",
        type=Path,
        default=None,
        help="Сохранить сгенерированный план в JSON и выйти",
    )
    parser.add_argument(
        "--data-file",
        type=Path,
        default=None,
        help="Файл для записи счётчика коммитов (по умолчанию: contributions.txt в репо)",
    )
    parser.add_argument(
        "--author-name",
        type=str,
        default=None,
        help="Имя автора git (по умолчанию: из git config)",
    )
    parser.add_argument(
        "--author-email",
        type=str,
        default=None,
        help="Email автора git (по умолчанию: из git config)",
    )
    parser.add_argument(
        "--message-prefix",
        type=str,
        default="chore: contribution",
        help="Префикс сообщения коммита",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Seed для воспроизводимой случайности",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Только показать план, без создания коммитов",
    )
    parser.add_argument(
        "--push",
        action="store_true",
        help="После генерации выполнить git push",
    )
    parser.add_argument(
        "--remote",
        type=str,
        default="origin",
        help="Remote для push (по умолчанию: origin)",
    )
    parser.add_argument(
        "--branch",
        type=str,
        default=None,
        help="Ветка для push (по умолчанию: текущая)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Не спрашивать подтверждение",
    )

    return parser.parse_args()


def parse_iso_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise SystemExit(f"Неверная дата '{value}'. Ожидается YYYY-MM-DD.") from exc


def run_git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {stderr}")
    return result.stdout.strip()


def ensure_git_repo(repo: Path) -> None:
    if not (repo / ".git").exists():
        raise SystemExit(f"Папка {repo} не является git-репозиторием.")


def get_git_identity(repo: Path, author_name: str | None, author_email: str | None) -> tuple[str, str]:
    name = author_name or run_git(repo, "config", "user.name")
    email = author_email or run_git(repo, "config", "user.email")
    if not name or not email:
        raise SystemExit(
            "Не заданы user.name / user.email. Укажите --author-name и --author-email "
            "или настройте git config."
        )
    return name, email


def resolve_period(args: argparse.Namespace) -> tuple[date, date]:
    end = parse_iso_date(args.end_date) if args.end_date else date.today() - timedelta(days=1)
    start = parse_iso_date(args.start_date) if args.start_date else end - timedelta(days=args.days - 1)
    if start > end:
        raise SystemExit("start-date не может быть позже end-date.")
    return start, end


def iter_days(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def is_weekday(day: date) -> bool:
    return day.weekday() < 5


def build_plan_from_mode(args: argparse.Namespace, start: date, end: date) -> list[DayPlan]:
    if args.seed is not None:
        random.seed(args.seed)

    if args.min_commits > args.max_commits:
        raise SystemExit("--min-commits не может быть больше --max-commits.")

    plan: list[DayPlan] = []

    for day in iter_days(start, end):
        commits = 0

        if args.mode == "full":
            commits = random.randint(args.min_commits, args.max_commits)
        elif args.mode == "weekdays":
            if is_weekday(day):
                commits = random.randint(args.min_commits, args.max_commits)
        elif args.mode == "steady":
            commits = random.randint(args.min_commits, args.max_commits)
        elif args.mode == "random":
            if random.random() <= args.activity_chance:
                commits = random.randint(args.min_commits, args.max_commits)

        if commits > 0:
            plan.append(DayPlan(day=day, commits=commits))

    return plan


def load_plan(path: Path) -> list[DayPlan]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Невалидный JSON в {path}: {exc}") from exc

    if not isinstance(raw, list):
        raise SystemExit("План должен быть JSON-массивом объектов.")

    plan: list[DayPlan] = []
    for item in raw:
        if not isinstance(item, dict) or "date" not in item or "commits" not in item:
            raise SystemExit('Каждый элемент плана: {"date": "YYYY-MM-DD", "commits": N}')
        day = parse_iso_date(str(item["date"]))
        commits = int(item["commits"])
        if commits < 0:
            raise SystemExit(f"commits не может быть отрицательным: {item}")
        if commits > 0:
            plan.append(DayPlan(day=day, commits=commits))

    plan.sort(key=lambda x: x.day)
    return plan


def export_plan(path: Path, plan: list[DayPlan]) -> None:
    payload = [{"date": item.day.isoformat(), "commits": item.commits} for item in plan]
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def random_time_on_day(day: date) -> datetime:
    hour = random.randint(9, 22)
    minute = random.randint(0, 59)
    second = random.randint(0, 59)
    return datetime.combine(day, time(hour, minute, second))


def format_git_date(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def ensure_data_file(repo: Path, data_file: Path | None) -> Path:
    target = data_file or repo / "contributions.txt"
    if not target.exists():
        target.write_text("0\n", encoding="utf-8")
    return target


def create_commit(
    repo: Path,
    data_file: Path,
    commit_dt: datetime,
    message: str,
    author_name: str,
    author_email: str,
) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": format_git_date(commit_dt),
        "GIT_COMMITTER_DATE": format_git_date(commit_dt),
        "GIT_AUTHOR_NAME": author_name,
        "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": author_name,
        "GIT_COMMITTER_EMAIL": author_email,
    }

    counter = int(data_file.read_text(encoding="utf-8").strip() or "0") + 1
    data_file.write_text(f"{counter}\n", encoding="utf-8")

    try:
        add_path = str(data_file.relative_to(repo))
    except ValueError:
        add_path = str(data_file)
    run_git(repo, "add", add_path)
    run_git(repo, "commit", "-m", message, env=env)


def print_summary(plan: list[DayPlan]) -> None:
    total_commits = sum(item.commits for item in plan)
    active_days = len(plan)
    print(f"Активных дней: {active_days}")
    print(f"Всего коммитов: {total_commits}")
    if plan:
        print(f"Период: {plan[0].day.isoformat()} — {plan[-1].day.isoformat()}")


def confirm(plan: list[DayPlan], args: argparse.Namespace) -> None:
    if args.yes or args.dry_run or args.export_plan:
        return

    print_summary(plan)
    answer = input("Создать коммиты? [y/N]: ").strip().lower()
    if answer not in ("y", "yes", "д", "да"):
        raise SystemExit("Отменено.")


def apply_plan(
    repo: Path,
    plan: list[DayPlan],
    data_file: Path,
    message_prefix: str,
    author_name: str,
    author_email: str,
) -> None:
    total = sum(item.commits for item in plan)
    done = 0

    for item in plan:
        for index in range(1, item.commits + 1):
            done += 1
            commit_dt = random_time_on_day(item.day)
            message = f"{message_prefix} {item.day.isoformat()} #{index}"
            create_commit(repo, data_file, commit_dt, message, author_name, author_email)
            print(f"[{done}/{total}] {message} @ {format_git_date(commit_dt)}")


def maybe_push(repo: Path, args: argparse.Namespace) -> None:
    if not args.push:
        return

    branch = args.branch or run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    print(f"Push в {args.remote}/{branch}...")
    run_git(repo, "push", args.remote, branch)
    print("Push выполнен.")


def main() -> int:
    args = parse_args()
    repo = args.repo.resolve()
    ensure_git_repo(repo)

    if args.plan:
        plan = load_plan(args.plan)
    else:
        start, end = resolve_period(args)
        plan = build_plan_from_mode(args, start, end)

    if args.export_plan:
        export_plan(args.export_plan, plan)
        print(f"План сохранён: {args.export_plan}")
        print_summary(plan)
        return 0

    if not plan:
        print("План пуст — нечего создавать.")
        return 0

    confirm(plan, args)

    if args.dry_run:
        print("\n--- DRY RUN ---")
        print_summary(plan)
        for item in plan[:10]:
            print(f"  {item.day.isoformat()}: {item.commits} commit(s)")
        if len(plan) > 10:
            print(f"  ... и ещё {len(plan) - 10} дней")
        return 0

    author_name, author_email = get_git_identity(repo, args.author_name, args.author_email)
    data_file = ensure_data_file(repo, args.data_file)

    print(f"Репозиторий: {repo}")
    print(f"Автор: {author_name} <{author_email}>")
    print(f"Файл данных: {data_file}")

    apply_plan(repo, plan, data_file, args.message_prefix, author_name, author_email)
    print_summary(plan)
    maybe_push(repo, args)
    print("\nГотово. Проверьте график на https://github.com — обновление может занять несколько минут.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nПрервано.", file=sys.stderr)
        raise SystemExit(130) from None

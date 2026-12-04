"""Exercise the packaged counter releases with Chromium and disposable SQLite databases."""

import argparse
import asyncio
import os
import select
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from playwright.async_api import async_playwright, expect


@contextmanager
def process(binary, command, database):
    env = dict(os.environ, COUNTER_DATABASE=str(database), COUNTER_HOST="127.0.0.1", COUNTER_PORT="0")
    output = subprocess.PIPE if command == "serve" else None
    with subprocess.Popen([binary, command], env=env, stdout=output, text=True) as child:
        try:
            yield child
        finally:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


@contextmanager
def server(binary, database):
    with process(binary, "serve", database) as child:
        if not select.select([child.stdout], [], [], 15)[0]:
            raise RuntimeError(f"{binary} did not announce its listening address")
        url = child.stdout.readline().strip()
        if not url.startswith("http://127.0.0.1:"):
            raise RuntimeError(f"{binary} reported an unexpected address {url!r}")
        yield url


async def counts_on_page(page, accepted, completed):
    await expect(page.locator("#accepted")).to_have_text(str(accepted), timeout=20_000)
    await expect(page.locator("#completed")).to_have_text(str(completed), timeout=20_000)


async def click(page):
    async with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/increment")
    ) as pending:
        await page.get_by_role("button", name="Increment", exact=True).click()
    response = await pending.value
    assert response.status == 202, response.status
    assert not response.request.post_data, "The browser must send only an increment intent"
    return await response.json()


def expected_counts(binary, accepted, completed):
    return {"revision": str(binary.parent.parent), "accepted": accepted, "completed": completed}


async def one_click_reaches_worker(browser, binary, database):
    with server(binary, database) as url, process(binary, "worker", database):
        page = await browser.new_page()
        await page.goto(url)
        await counts_on_page(page, 0, 0)
        started = time.monotonic()
        assert await click(page) == expected_counts(binary, 1, 0)
        await counts_on_page(page, 1, 0)
        await counts_on_page(page, 1, 1)
        assert time.monotonic() - started >= 5, "Completion appeared before the five-second delay"
        await page.reload()
        await counts_on_page(page, 1, 1)
        await page.close()
    print("PASS one click returns before completion and both counts survive reload", flush=True)


async def offline_worker_keeps_concurrent_clicks(browser, binary, database):
    with server(binary, database) as url:
        # Each new_page() owns an independent browser context. Leave the worker down for both clicks.
        first = await browser.new_page()
        second = await browser.new_page()
        await asyncio.gather(first.goto(url), second.goto(url))
        await asyncio.gather(counts_on_page(first, 0, 0), counts_on_page(second, 0, 0))
        replies = await asyncio.gather(click(first), click(second))
        assert sorted(replies, key=lambda value: value["accepted"]) == [
            expected_counts(binary, 1, 0),
            expected_counts(binary, 2, 0),
        ], replies
        await asyncio.gather(counts_on_page(first, 2, 0), counts_on_page(second, 2, 0))
        with process(binary, "worker", database):
            await asyncio.gather(counts_on_page(first, 2, 2), counts_on_page(second, 2, 2))
        await asyncio.gather(first.close(), second.close())
    print("PASS two concurrent browser sessions retain both jobs during worker downtime", flush=True)


def job_columns(database):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        return {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}


async def migrated_release_keeps_counts(browser, v1, v2, database):
    # The first scenario populated this database through the packaged v1 browser and worker.
    before = job_columns(database)
    assert "done" in before and "completed" not in before, before
    with server(v2, database) as url, process(v2, "worker", database):
        after = job_columns(database)
        assert "completed" in after and "done" not in after, after
        page = await browser.new_page()
        await page.goto(url)
        await counts_on_page(page, 1, 1)
        assert await click(page) == expected_counts(v2, 2, 1)
        await counts_on_page(page, 2, 1)
        await counts_on_page(page, 2, 2)

        subprocess.run([v2, "smoke", url, str(v2.parent.parent)], check=True, timeout=15)
        previous = subprocess.run(
            [v2, "smoke", url, str(v1.parent.parent)], capture_output=True, timeout=15
        )
        assert previous.returncode != 0, "Smoke accepted the previous release as the serving revision"
        snapshot = await page.request.get(f"{url.rstrip('/')}/api/counts")
        assert snapshot.ok
        assert await snapshot.json() == expected_counts(v2, 2, 2), "Smoke changed the counters"
        await page.close()
    print("PASS v2 migrates the populated v1 database and serves the expected revision", flush=True)


async def run(v1, v2, chromium):
    with tempfile.TemporaryDirectory(prefix="counter-acceptance-") as directory:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=chromium)
            try:
                populated = Path(directory) / "upgrade.sqlite"
                await one_click_reaches_worker(browser, v1, populated)
                await offline_worker_keeps_concurrent_clicks(browser, v2, Path(directory) / "offline.sqlite")
                await migrated_release_keeps_counts(browser, v1, v2, populated)
            finally:
                await browser.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run acceptance with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1", type=Path, required=True, help="v1 package's bin/counter")
    parser.add_argument("--v2", type=Path, required=True, help="v2 package's bin/counter")
    parser.add_argument("--chromium", required=True, help="Chromium executable")
    args = parser.parse_args()
    asyncio.run(run(args.v1.resolve(), args.v2.resolve(), args.chromium))

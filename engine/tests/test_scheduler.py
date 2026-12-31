import asyncio
import sys
import time
from concurrent.futures.process import BrokenProcessPool

import misbehaving
import psutil
import pytest
from PIL import Image

from forja_engine import scheduler
from forja_engine.registry import License, Manifest
from forja_engine.scheduler import BATCH, INTERACTIVE, DeviceLane, WorkItem
from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType
from forja_engine.vram import VramManager
from forja_engine.workers import StageFailed, WorkerPool


def _manifest(model: str) -> Manifest:
    return Manifest(model, model, "f", "x:Y", (StageType.SHAPE,), License("MIT", True))


def _item(model: str, seq: int, priority: int = BATCH) -> WorkItem:
    ctx = StageContext("s", StageType.SHAPE, [], {}, 0, None)  # type: ignore[arg-type]
    return WorkItem(f"r/{seq}", ctx, _manifest(model), priority, lambda a, b: None, seq=seq)


async def test_prefers_loaded_model_then_fifo():
    lane = DeviceLane("cuda:0", VramManager(1 << 34), WorkerPool(), fairness_cap=8, in_process=True)
    lane.current_model = "paint"
    for i, model in enumerate(["shape", "paint", "shape", "paint"]):
        lane.ready.append(_item(model, i))
    assert [lane.pick().seq for _ in range(4)][:2] == [1, 3]


async def test_fairness_cap_lets_other_models_run():
    lane = DeviceLane("cuda:0", VramManager(1 << 34), WorkerPool(), fairness_cap=2, in_process=True)
    lane.current_model, lane.streak = "paint", 2
    lane.ready += [_item("shape", 0), _item("paint", 1)]
    assert lane.pick().model == "shape"


async def test_interactive_jumps_the_queue():
    lane = DeviceLane("cuda:0", VramManager(1 << 34), WorkerPool(), fairness_cap=8, in_process=True)
    lane.current_model = "paint"
    lane.ready += [_item("paint", 0), _item("shape", 1, INTERACTIVE)]
    assert lane.pick().seq == 1
    await asyncio.sleep(0)


def test_nvidia_smi_parsing():
    from forja_engine.devices import parse_nvidia_smi

    devs = parse_nvidia_smi("0, NVIDIA GeForce RTX 4070 Ti, 12282, 560.35.03, 8.9\n")
    assert (
        devs[0].id == "cuda:0" and devs[0].vram_bytes == 12282 << 20 and devs[0].compute_capability == "8.9"
    )


def test_cuda_models_are_placed_on_the_gpu_lane():
    from forja_engine.registry import Registry
    from forja_engine.scheduler import Scheduler

    reg = Registry.load()
    s = Scheduler({"cuda:0": 11 << 30, "cpu": 8 << 30})
    assert s.place(reg.models["triposg"]) == "cuda:0"
    assert s.place(reg.models["stub-shape"]) == "cpu"


async def _until(condition, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


def _framing(tmp_path, name: str) -> StageContext:
    src = tmp_path / f"{name}.png"
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    img.paste((200, 40, 40, 255), (8, 8, 24, 24))
    img.save(src)
    out = tmp_path / name
    out.mkdir()
    return StageContext(name, StageType.FRAMING, [StageInput(src, ArtifactKind.IMAGE_PNG, "h")], {}, 0, out)


async def test_a_cpu_process_that_dies_leaves_the_next_stage_running(tmp_path):
    """A pool process that dies used to fail every later built-in stage until the engine restarted."""
    s = scheduler.Scheduler({"cpu": 1 << 30}, cpu_workers=1)
    try:
        with pytest.raises(BrokenProcessPool):
            await s.pool.run(misbehaving.die)
        result = await s.submit("r/next", _framing(tmp_path, "next"), None, BATCH, lambda a, b: None)
        assert result["outputs"][0]["kind"] == "image/png"
    finally:
        await s.stop()


async def test_a_builtin_stage_whose_process_dies_fails_with_words_and_frees_the_pool(tmp_path, monkeypatch):
    s = scheduler.Scheduler({"cpu": 1 << 30}, cpu_workers=1)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(scheduler, "_run_builtin", misbehaving.die)
            with pytest.raises(StageFailed, match="stopped unexpectedly"):
                await s.submit("r/dies", _framing(tmp_path, "dies"), None, BATCH, lambda a, b: None)
        result = await s.submit("r/next", _framing(tmp_path, "next"), None, BATCH, lambda a, b: None)
        assert result["outputs"]
    finally:
        await s.stop()


async def _hang(s: scheduler.Scheduler, tmp_path, monkeypatch) -> tuple[asyncio.Task, list[psutil.Process]]:
    """A built-in stage that never ends, once it and the program it started are running."""
    monkeypatch.setattr(scheduler, "_run_builtin", misbehaving.never_ends)
    ctx = _framing(tmp_path, "hangs")
    stage = asyncio.create_task(s.submit("r/hangs", ctx, None, BATCH, lambda a, b: None))
    pids = ctx.out_dir / "pids"
    await _until(lambda: pids.exists() or stage.done())
    return stage, [psutil.Process(int(pid)) for pid in pids.read_text(encoding="utf-8").split()]


async def test_cancelling_a_cpu_stage_ends_its_process_and_no_other(tmp_path, monkeypatch):
    """A cancel only reached stages still waiting for a process: one already running went on to its
    end, Blender included, holding a processor for a job that was gone."""
    s = scheduler.Scheduler({"cpu": 1 << 30}, cpu_workers=2)
    try:
        other = await s.pool.run(misbehaving.nap, 0)
        beside = asyncio.create_task(s.pool.run(misbehaving.nap, 3))
        await asyncio.sleep(0)
        stage, processes = await _hang(s, tmp_path, monkeypatch)
        await s.cancel("r/hangs")
        with pytest.raises(StageFailed) as failed:
            await asyncio.wait_for(stage, 10)
        assert failed.value.cancelled
        assert len(processes) == 2 and not psutil.wait_procs(processes, timeout=10)[1]
        assert await beside == other
    finally:
        await s.stop()


async def test_a_cpu_stage_past_its_limit_is_stopped_once_and_says_so(tmp_path, monkeypatch):
    s = scheduler.Scheduler({"cpu": 1 << 30}, cpu_workers=1, cpu_stage_seconds=3)
    try:
        with monkeypatch.context() as patched:
            stage, processes = await _hang(s, tmp_path, patched)
            started = time.monotonic()
            with pytest.raises(StageFailed, match=r"stopped after 0\.05 minutes") as failed:
                await asyncio.wait_for(stage, 20)
        assert not failed.value.cancelled and time.monotonic() - started < 5  # not tried again
        assert not psutil.wait_procs(processes, timeout=10)[1]
        result = await s.submit("r/next", _framing(tmp_path, "next"), None, BATCH, lambda a, b: None)
        assert result["outputs"]
    finally:
        await s.stop()


async def test_stopping_the_engine_ends_a_running_cpu_stage(tmp_path, monkeypatch):
    s = scheduler.Scheduler({"cpu": 1 << 30}, cpu_workers=1)
    stage, processes = await _hang(s, tmp_path, monkeypatch)
    await s.stop()
    assert not psutil.wait_procs(processes, timeout=10)[1]
    with pytest.raises(StageFailed):
        await asyncio.wait_for(stage, 10)


def _model(adapter: str) -> Manifest:
    return Manifest(
        f"test-{adapter.lower()}",
        adapter,
        "misbehaving",
        f"misbehaving:{adapter}",
        (StageType.SHAPE,),
        License("MIT", True),
        requirements={"cpu": {"status": "supported"}},
        python=sys.executable,
    )


async def test_cancelling_a_stage_whose_model_is_still_loading_never_runs_it(tmp_path, misbehaving_models):
    """The worker learns of a stage only once its model is loaded, so a cancel sent before that
    reached nobody: the stage ran in full, holding the device, for a run that was gone."""
    s = scheduler.Scheduler({"cpu": 8 << 30}, cpu_workers=1)
    s.start()
    marker = tmp_path / "ran"
    out = tmp_path / "out"
    out.mkdir()
    ctx = StageContext("s", StageType.SHAPE, [], {"marker": str(marker)}, 0, out)
    try:
        stage = asyncio.create_task(s.submit("r/s", ctx, _model("SlowToLoad"), BATCH, lambda a, b: None))
        await _until(lambda: s.lanes["cpu"].running is not None)
        await s.cancel("r/s")
        with pytest.raises(StageFailed) as failed:
            await asyncio.wait_for(stage, 60)
        assert failed.value.cancelled
        assert not marker.exists()
    finally:
        await s.stop()


async def test_freeing_memory_leaves_the_model_a_running_stage_holds(tmp_path, misbehaving_models):
    """ "Free GPU memory now" during a job waited for the running stage's worker to answer, so the
    request hung until the stage ended, and then unloaded the model the job's next stage needs."""
    s = scheduler.Scheduler({"cpu": 8 << 30}, cpu_workers=1)
    s.start()
    lane = s.lanes["cpu"]
    marker = tmp_path / "how-it-ended"
    out = tmp_path / "out"
    out.mkdir()
    ctx = StageContext("s", StageType.SHAPE, [], {"marker": str(marker), "seconds": 4}, 0, out)
    steps = []
    try:
        stage = asyncio.create_task(
            s.submit("r/s", ctx, _model("Slow"), BATCH, lambda step, total: steps.append(step))
        )
        await _until(lambda: bool(steps))
        await asyncio.wait_for(s.unload_all(), 2)
        assert "test-slow" in lane.vram.loaded
        await asyncio.wait_for(stage, 60)
        assert marker.read_text(encoding="utf-8") == "finished"
        # With nothing running, it frees everything.
        await s.unload_all()
        assert not lane.vram.loaded
    finally:
        await s.stop()

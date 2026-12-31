import { ArrowCounterClockwise, Pause, Play, X } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import type { RunDetail } from "../types";
import { Modal } from "./Modal";
import { STAGE_LABELS, formatDuration, statusLabel } from "./StageTimeline";

export function RunReplay({
  run,
  onClose,
}: {
  run: RunDetail;
  onClose: () => void;
}) {
  const [stages] = useState(() =>
    run.stages.filter((stage) => stage.status !== "not_reached"),
  );
  const total = stages.reduce((sum, stage) => sum + stage.duration_s, 0);
  const [elapsed, setElapsed] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [speed, setSpeed] = useState(20);
  useEffect(() => {
    if (!playing) return;
    let previous = performance.now();
    let frame = 0;
    const tick = (now: number) => {
      const delta = ((now - previous) / 1000) * speed;
      previous = now;
      setElapsed((value) => Math.min(total, value + delta));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed, total]);
  useEffect(() => {
    if (elapsed >= total) setPlaying(false);
  }, [elapsed, total]);
  let boundary = 0;
  return (
    <Modal className="replay-modal" titleId="replay-title" onClose={onClose}>
      <div className="replay-panel">
        <header className="drawer-head">
          <div>
            <span className="eyebrow">RECORDED RUN · 回放</span>
            <h2 id="replay-title">重走这次交付</h2>
            <code>{run.run_id}</code>
          </div>
          <button
            className="icon-button"
            onClick={onClose}
            aria-label="关闭运行回放"
          >
            <X size={20} />
          </button>
        </header>
        <p className="replay-intent">{run.intent}</p>
        <p className="section-caption">
          按各阶段累计耗时播放；不是实时运行，不重建重试的先后顺序。
        </p>
        <div className="replay-steps">
          {stages.map((stage) => {
            const start = boundary;
            boundary += stage.duration_s;
            const progress = stage.duration_s
              ? Math.min(1, Math.max(0, (elapsed - start) / stage.duration_s))
              : elapsed >= start
                ? 1
                : 0;
            return (
              <div
                className={`replay-step ${progress === 1 ? stage.status : ""}`}
                key={stage.name}
              >
                <span>{STAGE_LABELS[stage.name]}</span>
                <div className="replay-track">
                  <span style={{ width: `${progress * 100}%` }} />
                </div>
                <code>{formatDuration(stage.duration_s)}</code>
                <small>{statusLabel(stage.status)}</small>
              </div>
            );
          })}
        </div>
        <input
          className="replay-range"
          type="range"
          min="0"
          max={total}
          step="0.01"
          value={elapsed}
          onChange={(event) => {
            setElapsed(Number(event.target.value));
            setPlaying(false);
          }}
          aria-label="回放进度"
          aria-valuetext={`${formatDuration(elapsed)} / ${formatDuration(total)}`}
        />
        <div className="replay-controls">
          <button
            className="btn secondary"
            onClick={() => {
              if (elapsed >= total) setElapsed(0);
              setPlaying((value) => !value);
            }}
          >
            {playing ? <Pause size={16} /> : <Play size={16} />}
            {playing ? "暂停" : "播放"}
          </button>
          <button
            className="icon-button"
            onClick={() => {
              setElapsed(0);
              setPlaying(true);
            }}
            aria-label="重新回放"
          >
            <ArrowCounterClockwise size={18} />
          </button>
          <code>
            {formatDuration(elapsed)} / {formatDuration(total)}
          </code>
          <select
            aria-label="回放速度"
            value={speed}
            onChange={(event) => setSpeed(Number(event.target.value))}
          >
            <option value={5}>5×</option>
            <option value={10}>10×</option>
            <option value={20}>20×</option>
          </select>
        </div>
      </div>
    </Modal>
  );
}

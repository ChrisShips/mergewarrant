import { useEffect, useRef, useState } from "react";

// Only animate a changed value. A first paint always shows the recorded fact.
export function AnimatedNumber({
  value,
  format = (number) => Math.round(number).toLocaleString("en-US"),
}: {
  value: number;
  format?: (number: number) => string;
}) {
  const previous = useRef(value);
  const [display, setDisplay] = useState(value);
  useEffect(() => {
    const startValue = previous.current;
    previous.current = value;
    if (
      startValue === value ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      setDisplay(value);
      return;
    }
    let frame = 0;
    const start = performance.now();
    const tick = (time: number) => {
      const progress = Math.min((time - start) / 420, 1);
      setDisplay(startValue + (value - startValue) * (1 - (1 - progress) ** 3));
      if (progress < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return (
    <span aria-label={format(value)}>
      <span aria-hidden="true">{format(display)}</span>
    </span>
  );
}

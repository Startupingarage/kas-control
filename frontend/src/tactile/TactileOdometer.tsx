import { useEffect, useRef } from 'react';
import Odometer, { type OdometerFinish, type OdometerRed } from './odometer/odometer.mjs';
import './odometer/odometer.css';

type TactileOdometerProps = {
  value: number | null | undefined;
  finish?: OdometerFinish;
  digits?: number;
  size?: number;
  red?: OdometerRed;
  className?: string;
};

/**
 * Wraps the MIT-licensed Tactile UI Odometer as an aria-hidden visual drum counter.
 * Accessible text remains in the adjacent <strong> element so screen readers and tests
 * observe an exact number without multi-drum DOM noise.
 */
export function TactileOdometer({
  value,
  finish = 'ink',
  digits = 2,
  size = 28,
  red = 'none',
  className = '',
}: TactileOdometerProps) {
  const hostRef = useRef<HTMLSpanElement>(null);
  const instanceRef = useRef<Odometer | null>(null);
  const lastPropsRef = useRef<{ numeric: number; finish: OdometerFinish; digits: number; size: number; red: OdometerRed } | null>(null);
  const hasNumeric = typeof value === 'number' && Number.isFinite(value);
  const numeric = hasNumeric ? Math.max(0, Math.round(value)) : 0;

  useEffect(() => {
    if (!hasNumeric) return;
    const host = hostRef.current;
    if (!host) return;
    const odo = new Odometer(host, {
      value: numeric,
      digits,
      zeros: false,
      grouping: false,
      finish,
      red,
      bezel: 'bare',
      size,
      sound: false,
      announce: false,
      wear: 0.25,
    });
    instanceRef.current = odo;
    lastPropsRef.current = { numeric, finish, digits, size, red };
    return () => {
      odo.destroy();
      instanceRef.current = null;
      lastPropsRef.current = null;
    };
  }, [hasNumeric]);

  useEffect(() => {
    const odo = instanceRef.current;
    const prev = lastPropsRef.current;
    if (!hasNumeric || !odo || !prev) return;
    if (prev.numeric !== numeric) {
      odo.setValue(numeric);
      prev.numeric = numeric;
    }
    if (prev.finish !== finish || prev.red !== red || prev.digits !== digits || prev.size !== size) {
      odo.update({ finish, red, digits, size });
      prev.finish = finish;
      prev.red = red;
      prev.digits = digits;
      prev.size = size;
    }
  }, [hasNumeric, numeric, finish, red, digits, size]);

  if (!hasNumeric) {
    return (
      <span className={`tactile-odometer-placeholder ${className}`.trim()} aria-hidden="true">
        —
      </span>
    );
  }

  return (
    <span
      ref={hostRef}
      className={`tactile-odometer-host ${className}`.trim()}
      aria-hidden="true"
    />
  );
}

export type OdometerFinish = 'auto' | 'ink' | 'bone' | 'brass' | 'steel';
export type OdometerBezel = 'slot' | 'cells' | 'bare';
export type OdometerRed = 'none' | 'last' | 'decimals';

export interface OdometerOptions {
  value?: number;
  decimals?: number;
  prefix?: string;
  currency?: string;
  suffix?: string;
  locale?: string;
  grouping?: boolean;
  digits?: number;
  zeros?: boolean;
  finish?: OdometerFinish;
  red?: OdometerRed;
  bezel?: OdometerBezel;
  stiffness?: number;
  damping?: number;
  maxSpin?: number;
  count?: number;
  wear?: number;
  light?: number;
  size?: 'fit' | number;
  label?: string;
  sound?: boolean;
  announce?: boolean;
}

export declare class Odometer {
  constructor(host: HTMLElement, opts?: OdometerOptions);
  setValue(v: number, opts?: { instant?: boolean }): this;
  update(opts?: OdometerOptions): this;
  destroy(): void;
}

export default Odometer;

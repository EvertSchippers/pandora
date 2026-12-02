import { describe, expect, it } from 'vitest';
import { degToRad, formatEta, formatTimestamp, isValidId, parseNumber, radToDeg, slugifyId } from './units';

describe('units', () => {
  it('converts degrees and radians', () => {
    expect(degToRad(180)).toBeCloseTo(Math.PI);
    expect(radToDeg(Math.PI / 2)).toBeCloseTo(90);
    expect(radToDeg(degToRad(12.5))).toBeCloseTo(12.5);
  });

  it('parses user numbers', () => {
    expect(parseNumber('1.5')).toBe(1.5);
    expect(parseNumber(' -2,25 ')).toBe(-2.25);
    expect(parseNumber('1e-3')).toBe(0.001);
    expect(parseNumber('')).toBeNull();
    expect(parseNumber('abc')).toBeNull();
    expect(parseNumber(undefined)).toBeNull();
    expect(parseNumber(Number.NaN)).toBeNull();
    expect(parseNumber(3)).toBe(3);
  });

  it('formats the remaining time', () => {
    expect(formatEta(5.4)).toBe('5 s');
    expect(formatEta(80)).toBe('1 min 20 s');
    expect(formatEta(3725)).toBe('1 h 02 min');
    expect(formatEta(null)).toBe('');
    expect(formatEta(-1)).toBe('');
  });

  it('formats timestamps', () => {
    expect(formatTimestamp(0)).toBe('0:00.00');
    expect(formatTimestamp(65.5)).toBe('1:05.50');
    expect(formatTimestamp(null)).toBe('');
  });

  it('validates and derives ids', () => {
    expect(isValidId('abc_DEF-12')).toBe(true);
    expect(isValidId('')).toBe(false);
    expect(isValidId('a b')).toBe(false);
    expect(isValidId('x'.repeat(65))).toBe(false);
    expect(slugifyId('Garden Walk 01.mp4')).toBe('Garden-Walk-01');
    expect(slugifyId('...')).toBe('video');
    expect(isValidId(slugifyId('ünï çødé (final).mov'))).toBe(true);
  });
});

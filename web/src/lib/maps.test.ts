import { describe, expect, it } from 'vitest';
import { hasValidCoordinates, mapsUrl } from './maps';

describe('mapsUrl', () => {
  it('encodes text searches exactly as the operator pages do', () => {
    expect(mapsUrl('Av. Los Pinos 55, Providencia')).toBe(
      'https://www.google.com/maps/search/?api=1&query=Av.%20Los%20Pinos%2055%2C%20Providencia',
    );
    expect(mapsUrl('Los Robles 10, Ñuñoa')).toBe(
      'https://www.google.com/maps/search/?api=1&query=Los%20Robles%2010%2C%20%C3%91u%C3%B1oa',
    );
    expect(mapsUrl('Los Alerces 42, Ñuñoa')).toBe(
      'https://www.google.com/maps/search/?api=1&query=Los%20Alerces%2042%2C%20%C3%91u%C3%B1oa',
    );
  });

  it('accepts a coordinate pair', () => {
    expect(mapsUrl({ latitude: -33.4489, longitude: -70.6693 })).toBe(
      'https://www.google.com/maps/search/?api=1&query=-33.4489%2C-70.6693',
    );
  });
});

describe('hasValidCoordinates', () => {
  it.each([
    ['complete finite pair', { latitude: -33.45, longitude: -70.66 }, true],
    ['missing latitude', { longitude: -70.66 }, false],
    ['null', null, false],
    ['string coordinates', { latitude: '33.45', longitude: '-70.66' }, false],
    ['latitude 91', { latitude: 91, longitude: -70.66 }, false],
    ['longitude 181', { latitude: -33.45, longitude: 181 }, false],
    ['NaN', { latitude: Number.NaN, longitude: -70.66 }, false],
    ['Infinity', { latitude: Number.POSITIVE_INFINITY, longitude: -70.66 }, false],
  ])('%s', (_label, location, expected) => {
    expect(hasValidCoordinates(location)).toBe(expected);
  });
});

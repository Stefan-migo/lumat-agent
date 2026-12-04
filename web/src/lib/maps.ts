export type Coordinates = { latitude: number; longitude: number };

export function hasValidCoordinates(location: unknown): location is Coordinates {
  if (typeof location !== 'object' || location === null) return false;
  const { latitude, longitude } = location as Record<string, unknown>;
  return typeof latitude === 'number'
    && Number.isFinite(latitude)
    && latitude >= -90
    && latitude <= 90
    && typeof longitude === 'number'
    && Number.isFinite(longitude)
    && longitude >= -180
    && longitude <= 180;
}

export function mapsUrl(query: string | Coordinates): string {
  const value = typeof query === 'string' ? query : `${query.latitude},${query.longitude}`;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(value)}`;
}

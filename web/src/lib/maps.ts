export type Coordinates = { latitude: number; longitude: number };

export function mapsUrl(query: string | Coordinates): string {
  const value = typeof query === 'string' ? query : `${query.latitude},${query.longitude}`;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(value)}`;
}

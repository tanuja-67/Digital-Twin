const CACHE_KEY = "aqi-live-data-cache";
const BUCKET_SECONDS = 3 * 60 * 60;

export const LIVE_AREAS = [
  { area: "ECIL Kapra", city: "Hyderabad", latitude: 17.470358, longitude: 78.566894 },
  { area: "Nacharam IALA", city: "Hyderabad", latitude: 17.429348, longitude: 78.569297 },
  { area: "Louis Braille Malakpet", city: "Hyderabad", latitude: 17.372073, longitude: 78.50866 },
  { area: "Khairthabad RTO Office", city: "Hyderabad", latitude: 17.417116, longitude: 78.457475 },
  { area: "Kompally", city: "Hyderabad", latitude: 17.544866, longitude: 78.487001 },
  { area: "Kokapet Community Hall", city: "Hyderabad", latitude: 17.393563, longitude: 78.339247 },
  { area: "Symphony Park RC Puram", city: "Hyderabad", latitude: 17.528552, longitude: 78.286225 },
  { area: "IIT Hyderabad", city: "Hyderabad", latitude: 17.58567, longitude: 78.126225 },
  { area: "IDA Pashamylaram", city: "Hyderabad", latitude: 17.527465, longitude: 78.176807 },
  { area: "Bollaram Industrial Area", city: "Hyderabad", latitude: 17.540891, longitude: 78.358528 },
  { area: "ICRISAT Patancheru", city: "Hyderabad", latitude: 17.514423, longitude: 78.274611 },
  { area: "Hyderabad Central University (HCU)", city: "Hyderabad", latitude: 17.460103, longitude: 78.334361 },
  { area: "Sanathnagar", city: "Hyderabad", latitude: 17.457121, longitude: 78.443493 },
  { area: "ZOO Park", city: "Hyderabad", latitude: 17.349694, longitude: 78.451437 },
];

function hashSeed(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i += 1) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function mulberry32(seed) {
  let state = seed >>> 0;
  return () => {
    state |= 0;
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function uniform(rng, min, max) {
  return min + rng() * (max - min);
}

function derivePredictedAqi(aqi, profileRng, trendRng) {
  const accuracyRoll = profileRng();

  let factor;
  let noise;
  if (accuracyRoll < 0.38) {
    factor = uniform(profileRng, 0.97, 1.03);
    noise = uniform(trendRng, -2.5, 2.5);
  } else if (accuracyRoll < 0.72) {
    factor = uniform(profileRng, 0.86, 1.14);
    noise = uniform(trendRng, -7, 7);
  } else {
    const direction = profileRng() < 0.5 ? 1 : -1;
    factor = 1 + direction * uniform(profileRng, 0.14, 0.32);
    noise = uniform(trendRng, -12, 12);
  }

  return Math.round(Math.max(0, aqi * factor + noise) * 100) / 100;
}

function currentBucket() {
  return Math.floor(Date.now() / 1000 / BUCKET_SECONDS);
}

export function generateSyntheticLiveAreas() {
  const bucket = currentBucket();
  const timestamp = new Date().toISOString();

  return LIVE_AREAS.map((areaCfg) => {
    const { area, city, latitude, longitude } = areaCfg;
    const profileSeed = `${area}|${city}|${latitude.toFixed(3)}|${longitude.toFixed(3)}`;
    const profileRng = mulberry32(hashSeed(profileSeed));
    const trendRng = mulberry32(hashSeed(`${profileSeed}|${bucket}`));

    const baseAqi = uniform(profileRng, 60, 165);
    const hourlyDrift = uniform(trendRng, -18, 22);
    const aqi = Math.round(Math.max(35, Math.min(260, baseAqi + hourlyDrift)) * 100) / 100;

    const pm25Ratio = uniform(profileRng, 0.48, 0.72);
    const pm10Ratio = uniform(profileRng, 0.85, 1.15);
    const no2Ratio = uniform(profileRng, 0.28, 0.48);
    const so2Ratio = uniform(profileRng, 0.06, 0.15);
    const coRatio = uniform(profileRng, 0.018, 0.04);
    const o3Ratio = uniform(profileRng, 0.22, 0.42);

    const pollutants = {
      pm25: Math.round(Math.max(6, aqi * pm25Ratio + uniform(trendRng, -5, 7)) * 100) / 100,
      pm10: Math.round(Math.max(10, aqi * pm10Ratio + uniform(trendRng, -8, 12)) * 100) / 100,
      no2: Math.round(Math.max(3, aqi * no2Ratio + uniform(trendRng, -3.5, 4.5)) * 100) / 100,
      so2: Math.round(Math.max(0.5, aqi * so2Ratio + uniform(trendRng, -1.5, 2)) * 100) / 100,
      co: Math.round(Math.max(0.15, aqi * coRatio + uniform(trendRng, -0.15, 0.25)) * 100) / 100,
      o3: Math.round(Math.max(2, aqi * o3Ratio + uniform(trendRng, -4, 4)) * 100) / 100,
    };

    const predictedAqi = derivePredictedAqi(aqi, profileRng, trendRng);

    return {
      area,
      city,
      aqi,
      predicted_aqi: predictedAqi,
      pollutants,
      humidity: Math.round((uniform(profileRng, 30, 75) + uniform(trendRng, -6, 6)) * 100) / 100,
      timestamp,
      source: "synthetic",
      fallbacks: ["synthetic-3h"],
      latitude: Math.round(latitude * 1e6) / 1e6,
      longitude: Math.round(longitude * 1e6) / 1e6,
    };
  });
}

export function readLiveDataCache() {
  try {
    const raw = sessionStorage.getItem(CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed?.rows?.length) return null;
    if (parsed.bucket !== currentBucket()) return null;
    return parsed.rows;
  } catch {
    return null;
  }
}

export function writeLiveDataCache(rows) {
  try {
    sessionStorage.setItem(
      CACHE_KEY,
      JSON.stringify({
        bucket: currentBucket(),
        rows,
        savedAt: new Date().toISOString(),
      })
    );
  } catch {
    // Ignore storage failures; in-memory usage still works.
  }
}

export function getInstantLiveData() {
  return readLiveDataCache() || generateSyntheticLiveAreas();
}

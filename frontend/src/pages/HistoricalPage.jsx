import { useEffect, useMemo, useState } from "react";
import { CircleMarker, MapContainer, Popup, TileLayer } from "react-leaflet";
import "leaflet/dist/leaflet.css";
import { fetchAqiByDate, fetchZoneSummary } from "../services/api.js";

const AQI_SCALE = [
  { max: 50, label: "Good", color: "#2E7D32" },
  { max: 100, label: "Moderate", color: "#EF6C00" },
  { max: 200, label: "Poor", color: "#C62828" },
  { max: Infinity, label: "Severe", color: "#546B41" },
];

function getAqiColor(aqi) {
  const n = Number(aqi ?? 0);
  return AQI_SCALE.find((step) => n <= step.max)?.color || AQI_SCALE[AQI_SCALE.length - 1].color;
}

function formatNum(v) {
  return v == null ? "N/A" : Number(v).toFixed(1);
}

function MetricCard({ label, value, sub, color }) {
  return (
    <article
      className="panel-card floating-lift"
      style={{ padding: 12, display: "grid", gap: 4 }}
    >
      <div style={{ color: "rgba(84,107,65,0.75)", fontSize: "0.8rem", textTransform: "uppercase" }}>
        {label}
      </div>
      <div style={{ color: color || "#546B41", fontSize: "1.1rem", fontWeight: 800 }}>{value}</div>
      {sub && <div style={{ color: "rgba(84,107,65,0.7)", fontSize: "0.84rem" }}>{sub}</div>}
    </article>
  );
}

export function HistoricalPage() {
  const [selectedDate, setSelectedDate] = useState("2023-09-01");
  const [stations, setStations] = useState([]);
  const [summary, setSummary] = useState(null);
  const [message, setMessage] = useState("");
  const [zones, setZones] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    let active = true;

    async function load() {
      try {
        setLoading(true);
        setError(null);
        const [byDate, zoneRows] = await Promise.all([
          fetchAqiByDate(selectedDate),
          fetchZoneSummary(),
        ]);
        if (!active) return;
        setStations(Array.isArray(byDate?.data) ? byDate.data : []);
        setSummary(byDate?.summary || null);
        setMessage(byDate?.message || "");
        setZones(Array.isArray(zoneRows) ? zoneRows : []);
      } catch (e) {
        if (active) setError(e.message || "Failed to load historical AQI data");
      } finally {
        if (active) setLoading(false);
      }
    }

    load();
    return () => {
      active = false;
    };
  }, [selectedDate]);

  const center = useMemo(() => {
    if (!stations.length) return [17.44, 78.42];
    const lat = stations.reduce((acc, row) => acc + Number(row.latitude), 0) / stations.length;
    const lon = stations.reduce((acc, row) => acc + Number(row.longitude), 0) / stations.length;
    return [lat, lon];
  }, [stations]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
      <section
        className="fade-up stagger-1"
        style={{ display: "flex", flexWrap: "wrap", gap: "0.75rem", alignItems: "center" }}
      >
        <h2 style={{ margin: 0, fontSize: "1.1rem", color: "var(--ink)" }}>Historical AQI by Date</h2>
        <label style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--ink-soft)" }}>
          Date
          <input
            type="date"
            value={selectedDate}
            onChange={(e) => setSelectedDate(e.target.value)}
            className="theme-select"
            style={{ padding: "8px 10px" }}
          />
        </label>
      </section>

      {loading && <p style={{ color: "var(--ink-soft)", margin: 0 }}>Loading AQI for {selectedDate}...</p>}

      {error && (
        <p style={{ color: "#546B41", margin: 0 }}>
          {error} - is the Flask server running on port 5000?
        </p>
      )}

      {!loading && !error && message && (
        <p style={{ color: "var(--ink-soft)", margin: 0 }}>{message}</p>
      )}

      {!loading && !error && summary && (
        <section
          className="fade-up stagger-2"
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))",
            gap: 10,
          }}
        >
          <MetricCard
            label="Average AQI"
            value={formatNum(summary.average_aqi)}
            sub={selectedDate}
            color={getAqiColor(summary.average_aqi)}
          />
          <MetricCard
            label="Best Station"
            value={formatNum(summary.best_station?.aqi)}
            sub={summary.best_station?.name || "N/A"}
            color="#2E7D32"
          />
          <MetricCard
            label="Worst Station"
            value={formatNum(summary.worst_station?.aqi)}
            sub={summary.worst_station?.name || "N/A"}
            color="#C62828"
          />
          <MetricCard label="Stations Found" value={String(stations.length)} sub="On selected date" />
        </section>
      )}

      {zones.length > 0 && (
        <section
          className="surface-card fade-up stagger-3 floating-lift"
          style={{ padding: 12, display: "grid", gap: 10 }}
        >
          <h3 style={{ margin: 0, fontSize: "1.05rem", color: "var(--ink)" }}>Zone-wise AQI</h3>
          <div style={{ display: "grid", gap: 8, gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))" }}>
            {zones.map((zone) => (
              <div
                key={zone.zone}
                style={{
                  border: "1px solid rgba(84,107,65,0.26)",
                  borderRadius: 10,
                  padding: 10,
                  background: "#FFF8EC",
                }}
              >
                <div style={{ color: "var(--ink-soft)", fontSize: "0.78rem" }}>{zone.zone || "Unzoned"}</div>
                <div style={{ color: getAqiColor(zone.average_aqi), fontWeight: 800, fontSize: "1.1rem" }}>
                  {formatNum(zone.average_aqi)}
                </div>
                <div style={{ color: "var(--ink-soft)", fontSize: "0.82rem" }}>
                  {zone.station_count} stations
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {stations.length > 0 && (
        <section
          className="surface-card floating-lift"
          style={{ padding: 12, height: 420 }}
        >
          <h3 style={{ margin: "0 0 12px", fontSize: "1.05rem", color: "var(--ink)" }}>
            Station Map ({selectedDate})
          </h3>
          <div style={{ height: 360, borderRadius: 10, overflow: "hidden" }}>
            <MapContainer center={center} zoom={10} style={{ height: "100%", width: "100%" }}>
              <TileLayer
                attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
                url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
              />
              {stations.map((station) => (
                <CircleMarker
                  key={station.station_name}
                  center={[Number(station.latitude), Number(station.longitude)]}
                  radius={10}
                  pathOptions={{
                    color: getAqiColor(station.aqi),
                    fillColor: getAqiColor(station.aqi),
                    fillOpacity: 0.85,
                  }}
                >
                  <Popup>
                    <div>
                      <strong>{station.station_name}</strong>
                      <div>Zone: {station.zone || "N/A"}</div>
                      <div>AQI: {formatNum(station.aqi)}</div>
                    </div>
                  </Popup>
                </CircleMarker>
              ))}
            </MapContainer>
          </div>
        </section>
      )}
    </div>
  );
}

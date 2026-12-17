"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, errorText, type Device } from "@cos/api-client";
import { Card, ErrorBox, btn, btnPrimary, fmtAgo } from "@cos/ui";
import { useLiveEvents } from "@/components/LiveEvents";
import { DeviceIcon, PLATFORM_LABELS } from "@/components/tasks";

function PairingCode({ onClose }: { onClose: () => void }) {
  const [code, setCode] = useState<{ code: string; expires_at: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const generate = useCallback(() => {
    api
      .pairingCode()
      .then((c) => {
        setCode(c);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not create a pairing code.")));
  }, []);

  useEffect(() => {
    generate();
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [generate]);

  const remaining = code ? Math.max(0, Math.round((Date.parse(code.expires_at) - now) / 1000)) : 0;
  return (
    <Card
      title="Pair a device"
      action={
        <button onClick={onClose} className={btn}>
          Close
        </button>
      }
    >
      {error && <ErrorBox>{error}</ErrorBox>}
      {code && (
        <div className="text-center">
          <div
            className={`font-mono text-4xl font-semibold tracking-[0.3em] break-all sm:text-5xl ${remaining === 0 ? "text-slate-400 line-through" : ""}`}
            aria-live="polite"
          >
            {code.code}
          </div>
          <p className="mt-2 text-sm text-slate-500">
            {remaining > 0
              ? `Expires in ${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}`
              : "This code has expired."}
          </p>
          <p className="mx-auto mt-4 max-w-md text-sm text-slate-600 dark:text-slate-300">
            Enter this code in the Chief of Staff app on your desktop, phone or watch. The code works once and only
            for your account.
          </p>
          {remaining === 0 && (
            <button onClick={generate} className={`${btnPrimary} mt-4`}>
              New code
            </button>
          )}
        </div>
      )}
    </Card>
  );
}

export default function DevicesPage() {
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pairing, setPairing] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const load = useCallback(() => {
    api
      .devices()
      .then((r) => {
        setDevices(r.devices);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load devices.")));
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, [load]);

  const { connected } = useLiveEvents((e) => {
    if (e.type !== "device.status") return;
    setDevices((cur) => {
      if (!cur) return cur;
      if (!cur.some((d) => d.id === e.data.device_id)) {
        load(); // a newly paired device: the single-use code is spent, so hide it
        setPairing(false);
        return cur;
      }
      return cur.map((d) =>
        d.id === e.data.device_id ? { ...d, online: e.data.online, last_seen_at: new Date().toISOString() } : d,
      );
    });
  });

  useEffect(() => {
    if (connected) return;
    const t = setInterval(load, 15_000);
    return () => clearInterval(t);
  }, [connected, load]);

  const revoke = async (d: Device) => {
    if (!window.confirm(`Revoke “${d.name}”? It will be signed out immediately and must be paired again.`)) return;
    setBusy(d.id);
    try {
      await api.revokeDevice(d.id);
      load();
    } catch (err) {
      setError(errorText(err, "Could not revoke the device."));
    } finally {
      setBusy(null);
    }
  };

  const active = devices?.filter((d) => d.status === "active") ?? [];
  const revoked = devices?.filter((d) => d.status === "revoked") ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Devices</h1>
        {!pairing && (
          <button onClick={() => setPairing(true)} className={btnPrimary}>
            Pair a device
          </button>
        )}
      </div>
      {pairing && <PairingCode onClose={() => { setPairing(false); load(); }} />}
      {error && <ErrorBox>{error}</ErrorBox>}

      <Card title="Paired devices">
        {devices === null ? (
          <p className="text-sm text-slate-500">Loading…</p>
        ) : active.length === 0 ? (
          <p className="text-sm text-slate-500">
            No devices yet. Install the desktop app from the{" "}
            <Link href="/download" className="text-brand-700 underline dark:text-brand-100">
              download page
            </Link>
            , then pair it here.
          </p>
        ) : (
          <ul className="divide-y divide-slate-200 dark:divide-slate-800">
            {active.map((d) => (
              <li key={d.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex min-w-0 items-center gap-3">
                  <span className="relative text-slate-500">
                    <DeviceIcon kind={d.kind} />
                    <span
                      className={`absolute -right-1 -bottom-1 h-2.5 w-2.5 rounded-full border-2 border-white dark:border-slate-900 ${d.online ? "bg-emerald-500" : "bg-slate-300 dark:bg-slate-600"}`}
                      aria-label={d.online ? "Online" : "Offline"}
                    />
                  </span>
                  <div className="min-w-0">
                    <div className="truncate font-medium">{d.name}</div>
                    <div className="truncate text-xs text-slate-500">
                      {PLATFORM_LABELS[d.platform] ?? d.platform}
                      {d.app_version ? ` · v${d.app_version}` : ""} ·{" "}
                      {d.online ? "online now" : `last seen ${fmtAgo(d.last_seen_at, now)}`}
                    </div>
                  </div>
                </div>
                <button
                  onClick={() => revoke(d)}
                  disabled={busy === d.id}
                  className={`${btn} self-start text-rose-700 sm:self-center dark:text-rose-400`}
                >
                  {busy === d.id ? "Revoking…" : "Revoke"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {revoked.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-slate-500">Revoked devices ({revoked.length})</summary>
          <ul className="mt-2 space-y-1 text-xs text-slate-500">
            {revoked.map((d) => (
              <li key={d.id}>
                {d.name} · {PLATFORM_LABELS[d.platform] ?? d.platform} · paired {new Date(d.created_at).toLocaleDateString()}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

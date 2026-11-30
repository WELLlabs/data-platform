import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import Ic from "./wd/Icons";
import { dataset_activity_endpoint } from "../api/endpoints";

const PAGE_SIZE = 8;
// The audit row is written just after the response, so wait briefly before
// re-reading after an action on this page.
const REFRESH_DELAY_MS = 1000;

export const ACTIVITY_FILTERS = [
  { key: "all", label: "All activity" },
  { key: "edits", label: "Edits" },
  { key: "owners", label: "Owner changes" },
  { key: "downloads", label: "Downloads" },
];

// Icon and colour per action. Tones: add (green), edit (blue),
// remove (rust), access (amber), neutral (slate).
const ACTION_STYLE = {
  "dataset.viewed": { icon: "eye", tone: "neutral" },
  "dataset.created": { icon: "folder", tone: "add" },
  "dataset.updated": { icon: "edit", tone: "edit" },
  "dataset.approved": { icon: "check", tone: "add" },
  "dataset.rejected": { icon: "close", tone: "remove" },
  "dataset.deleted": { icon: "trash", tone: "remove" },
  "dataset.downloaded": { icon: "dl", tone: "neutral" },
  "file.added": { icon: "plus", tone: "add" },
  "file.updated": { icon: "edit", tone: "edit" },
  "file.deleted": { icon: "trash", tone: "remove" },
  "file.downloaded": { icon: "dl", tone: "neutral" },
  "owner.added": { icon: "user", tone: "access" },
  "owner.removed": { icon: "user", tone: "remove" },
};

const GONE_ACTIONS = new Set([
  "file.deleted",
  "dataset.deleted",
  "dataset.rejected",
  "owner.removed",
]);

const TARGET_KIND = { dataset: "Dataset", file: "File", owner: "Owner" };

function toDate(iso) {
  const d = iso ? new Date(iso) : null;
  return d && !Number.isNaN(d.getTime()) ? d : null;
}

export function formatActivityTime(iso) {
  const d = toDate(iso);
  if (!d) return iso || "";
  return d.toLocaleString("en-US", {
    month: "long",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

/** Short time for the collapsed row: "Now", "5m", "3h", "Yesterday", "Nov 19". */
export function shortTime(iso, now = new Date()) {
  const d = toDate(iso);
  if (!d) return "";
  const mins = Math.floor((now - d) / 60000);
  if (mins < 1) return "Now";
  if (mins < 60) return `${mins}m`;
  const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86400000);
  if (days === 0) return `${Math.floor(mins / 60)}h`;
  if (days === 1) return "Yesterday";
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    ...(d.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  });
}

function ActivityItem({ it, open, onToggle, currentUserId }) {
  const uid = useId();
  const style = ACTION_STYLE[it.action] || { icon: "info", tone: "neutral" };
  const isYou =
    currentUserId && it.user_id && String(currentUserId) === String(it.user_id);
  const gone = GONE_ACTIONS.has(it.action);
  const kind = TARGET_KIND[it.target_type];

  return (
    <li className={"act-item" + (open ? " open" : "")}>
      <button
        type="button"
        className="act-sum"
        aria-expanded={open}
        aria-controls={`${uid}-detail`}
        onClick={onToggle}
      >
        <span className={`act-mark ${style.tone}`} aria-hidden="true">
          <Ic name={style.icon} size={13} sw={2} />
        </span>
        <span className="act-sum-text">
          <span className="act-label">{it.action_label || it.action}</span>
          <span className={"act-sum-target" + (gone ? " is-gone" : "")}>
            {it.target_name || "Untitled"}
          </span>
        </span>
        <span className="act-sum-time">
          <time dateTime={it.timestamp} title={formatActivityTime(it.timestamp)}>
            {shortTime(it.timestamp)}
          </time>
        </span>
        <span className="act-chev" aria-hidden="true">
          <Ic name="chev" size={14} sw={2} />
        </span>
      </button>

      <div className="act-body" id={`${uid}-detail`} role="region" aria-label="Activity details">
        <div className="act-body-inner">
          {open && (
          <dl className="act-dl">
            <dt>Action</dt>
            <dd>{it.action_label || it.action}</dd>

            <dt>Action by</dt>
            <dd>
              {it.user_id ? (
                <Link to={`/profile?id=${encodeURIComponent(it.user_id)}`}>{it.user_name}</Link>
              ) : (
                <span className="act-muted">{it.user_name}</span>
              )}
              {isYou && <span className="act-you">You</span>}
            </dd>

            <dt>Action at</dt>
            <dd>
              <span className={it.target_type === "file" ? "act-file" : undefined}>
                {it.target_name || "Untitled"}
              </span>
              {kind && <span className="act-muted"> ({kind.toLowerCase()}{gone ? ", no longer here" : ""})</span>}
            </dd>

            {it.changed && it.changed.length > 0 && (
              <>
                <dt>Changed</dt>
                <dd>{it.changed.join(", ")}</dd>
              </>
            )}

            <dt>Timestamp</dt>
            <dd>{formatActivityTime(it.timestamp)}</dd>
          </dl>
          )}
        </div>
      </div>
    </li>
  );
}

const EMPTY_TEXT = {
  all: "No activity yet. Edits, uploads, downloads, and owner changes will appear here.",
  edits: "No edits yet.",
  owners: "No owner changes yet.",
  downloads: "No downloads yet.",
};

/**
 * Activity for a dataset, read from the audit log, as a card in the page's
 * right-hand rail. Each entry is collapsed to a summary and expands to show
 * who did it, what it touched, and when.
 * Shown only to users with privileges.view_activity.
 * `refreshKey` changes when the page reloads the dataset after an action.
 */
export default function DatasetActivityLog({ datasetId, refreshKey, currentUserId }) {
  const selectId = useId();
  const [kind, setKind] = useState("all");
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [openId, setOpenId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const firstLoad = useRef(true);
  const requestSeq = useRef(0);

  const fetchPage = useCallback(
    async (offset, forKind) => {
      const params = new URLSearchParams({
        dataset_id: datasetId,
        limit: String(PAGE_SIZE),
        offset: String(offset),
        kind: forKind,
      });
      const res = await fetch(`${dataset_activity_endpoint}?${params}`, {
        credentials: "include",
      });
      if (!res.ok) {
        let msg = "The server did not return the activity log.";
        try {
          const body = await res.json();
          if (body?.detail) msg = body.detail;
        } catch {
          // keep default message
        }
        throw new Error(msg);
      }
      return res.json();
    },
    [datasetId]
  );

  const reload = useCallback(
    async (forKind) => {
      if (!datasetId) return;
      const seq = ++requestSeq.current;
      setLoading(true);
      setError("");
      try {
        const data = await fetchPage(0, forKind);
        if (seq !== requestSeq.current) return;
        setItems(data.items || []);
        setTotal(data.total || 0);
      } catch (e) {
        if (seq === requestSeq.current) setError(e.message);
      } finally {
        if (seq === requestSeq.current) setLoading(false);
      }
    },
    [datasetId, fetchPage]
  );

  useEffect(() => {
    if (firstLoad.current) {
      firstLoad.current = false;
      reload(kind);
      return undefined;
    }
    const t = setTimeout(() => reload(kind), REFRESH_DELAY_MS);
    return () => clearTimeout(t);
    // kind changes are handled by chooseKind, not here
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload, refreshKey]);

  const chooseKind = (next) => {
    setKind(next);
    setOpenId(null);
    reload(next);
  };

  const loadMore = async () => {
    setLoadingMore(true);
    setError("");
    try {
      const data = await fetchPage(items.length, kind);
      setItems((prev) => [...prev, ...(data.items || [])]);
      setTotal(data.total || 0);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoadingMore(false);
    }
  };

  const remaining = Math.max(0, total - items.length);

  return (
    <section className="rail-card act-card" id="sec-activity" aria-labelledby="act-title">
      <div className="act-head">
        <h4 id="act-title">Activity</h4>
        <button
          type="button"
          className="act-refresh"
          onClick={() => reload(kind)}
          disabled={loading}
          aria-label="Refresh activity"
          title="Refresh"
        >
          <Ic name="refresh" size={14} sw={2} />
        </button>
      </div>

      <div className="act-filter">
        <label className="sr-only" htmlFor={selectId}>
          Show
        </label>
        <select
          id={selectId}
          value={kind}
          onChange={(e) => chooseKind(e.target.value)}
        >
          {ACTIVITY_FILTERS.map((f) => (
            <option key={f.key} value={f.key}>
              {f.label}
            </option>
          ))}
        </select>
        {!loading && (
          <span className="act-total">
            {total} {total === 1 ? "entry" : "entries"}
          </span>
        )}
      </div>

      {error && (
        <div className="act-error" role="alert">
          <span>Activity did not load. {error}</span>
          <button type="button" className="btn btn-quiet" onClick={() => reload(kind)}>
            Try again
          </button>
        </div>
      )}

      {loading ? (
        <ul className="act-list" aria-hidden="true">
          {[0, 1, 2].map((i) => (
            <li className="act-item act-skeleton" key={i}>
              <span className="act-mark neutral" />
              <span className="act-sum-text">
                <span className="sk" style={{ width: "75%" }} />
                <span className="sk" style={{ width: "50%" }} />
              </span>
            </li>
          ))}
        </ul>
      ) : items.length === 0 && !error ? (
        <p className="act-empty">{EMPTY_TEXT[kind]}</p>
      ) : (
        <ul className="act-list">
          {items.map((it) => (
            <ActivityItem
              key={it.id}
              it={it}
              open={openId === it.id}
              onToggle={() => setOpenId((cur) => (cur === it.id ? null : it.id))}
              currentUserId={currentUserId}
            />
          ))}
        </ul>
      )}

      {!loading && remaining > 0 && (
        <button type="button" className="act-more" onClick={loadMore} disabled={loadingMore}>
          {loadingMore ? "Loading…" : `Show older (${remaining} more)`}
        </button>
      )}
    </section>
  );
}

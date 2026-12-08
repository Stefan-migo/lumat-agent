import { useState } from "react";
import { ArrowRight } from "lucide-react";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Icon } from "../primitives/Icon";
import { Textarea } from "../primitives/Textarea";
import type { Column } from "../shared/DataTable";
import { DataTable } from "../shared/DataTable";
import { EmptyState } from "../shared/EmptyState";
import { Markdown } from "../shared/Markdown";
import { withoutStoredIdentity } from "../shared/ConversationSummary";
import { memoryStatusLabel, memoryStatusTone, memoryTypeLabel, memoryTypeTone } from "../shared/toneMaps";
import type { Memory, MemoryRelation, MemoryRelationKind } from "../../types";

export type MemoryHandler = (memoryId: number) => void;
export type MemoryPinHandler = (memoryId: number, pin: boolean) => void;

export interface ClientMemoriesProps {
  /** Customer-scoped memories for the ficha (MEM-6). */
  memories: Memory[];
  /** Upsert a new memory; the parent refreshes the list. */
  onUpsert?: (contenido: string) => void;
  onDelete?: MemoryHandler;
  onPin?: MemoryPinHandler;
  pendingRelations?: MemoryRelation[];
  onResolveRelation?: (relationId: number, relation: MemoryRelationKind) => Promise<void> | void;
  compact?: boolean;
  onViewAll?: () => void;
  bare?: boolean;
  /** Conversation the extract was captured from, when the caller knows it. A row carries its own
   *  `origin_thread_id` (the panel serializer exposes it), so this is only the fallback for a caller
   *  that resolves the source itself; without either the eyebrow names the memory type. */
  sourceConversationId?: number | null;
}

/** Eyebrow naming where the extract came from: the conversation the row was captured from, else the
 *  memory type. Never a conversation id the row does not carry. */
const sourceEyebrow = (memory: Memory, sourceConversationId?: number | null) => {
  const conversationId = memory.origin_thread_id ?? (sourceConversationId != null ? String(sourceConversationId) : null);
  return conversationId != null
    ? `CONVERSACIÓN #${conversationId}`
    : memoryTypeLabel(memory.tipo).toLocaleUpperCase("es-CL");
};

/** Ficha memories panel (MEM-6): list + edit + delete + mark(pin) over the
 *  customer's `scope='customer'` memories. Reuses primitives (Card,
  *  DataTable, Textarea, Button) per the ClientFicha pattern.
 *  Pure-presentational: the parent owns fetch + mutation wiring. */
export function ClientMemories({
  memories,
  onUpsert,
  onDelete,
  onPin,
  pendingRelations = [],
  onResolveRelation,
  compact = false,
  onViewAll,
  bare = false,
  sourceConversationId,
}: ClientMemoriesProps) {
  const [draft, setDraft] = useState("");
  const [resolvingId, setResolvingId] = useState<number | null>(null);
  const featuredMemo = memories.find((memory) => memory.topic_key === "customer_memo") ?? (compact ? memories[0] : undefined);
  const tableMemories = featuredMemo
    ? memories.filter((memory) => memory.id !== featuredMemo.id)
    : memories;
  const renderActions = (memory: Memory) => (
    <div className="table__actions">
      {onPin ? (
        <Button variant="secondary" onClick={() => onPin(memory.id, !memory.pin)}>
          {memory.pin ? "Quitar pin" : "Fijar"}
        </Button>
      ) : null}
      {onDelete ? (
        <Button variant="secondary" onClick={() => onDelete(memory.id)}>
          Eliminar
        </Button>
      ) : null}
    </div>
  );

  const columns: Column<Memory>[] = [
    {
      key: "tipo",
      header: "Tipo",
      render: (m) => <Badge tone={memoryTypeTone(m.tipo)}>{memoryTypeLabel(m.tipo)}</Badge>,
    },
    { key: "titulo", header: "Titulo", render: (m) => m.titulo ?? "—" },
    { key: "contenido", header: "Contenido", render: (m) => (m.contenido ? withoutStoredIdentity(m.contenido) : "—") },
    {
      key: "status",
      header: "Estado",
      render: (m) => <Badge tone={memoryStatusTone(m.status)}>{memoryStatusLabel(m.status)}</Badge>,
    },
    { key: "pin", header: "Pin", render: (m) => (m.pin ? "✓" : "—") },
  ];

  const content = <>
      {compact ? <header className="client-ficha__card-heading"><div className="client-ficha__memory-title"><h2>Memoria del cliente</h2><Badge>{memories.length}</Badge></div><Button className="client-ficha__text-action" onClick={onViewAll}>Ver todo<Icon icon={ArrowRight} /></Button></header> : null}
      {featuredMemo && compact ? (
        // One row, one line (S4): the source eyebrow, the rendered extract, its state chip.
        <article className="client-memories__memo">
          <p className="client-memories__memo-source">{sourceEyebrow(featuredMemo, sourceConversationId)}</p>
          <div className="client-memories__memo-text"><Markdown content={withoutStoredIdentity(featuredMemo.contenido ?? "")} /></div>
          <span className="client-memories__memo-state"><Badge tone={memoryStatusTone(featuredMemo.status)}>{memoryStatusLabel(featuredMemo.status)}</Badge></span>
        </article>
      ) : null}
      {featuredMemo && !compact ? (
        <div className="client-memories__memo">
          <p className="client-memories__memo-text">{withoutStoredIdentity(featuredMemo.contenido ?? "")}</p>
          <div>{!compact ? <Badge tone={memoryTypeTone(featuredMemo.tipo)}>{memoryTypeLabel(featuredMemo.tipo)}</Badge> : null}<Badge tone={memoryStatusTone(featuredMemo.status)}>{memoryStatusLabel(featuredMemo.status)}</Badge></div>
          {renderActions(featuredMemo)}
        </div>
      ) : null}
      {compact && !featuredMemo ? <EmptyState title="Sin memorias todavía" /> : null}
      {!compact ? <DataTable
        columns={columns}
        rows={tableMemories}
        emptyMessage="Sin memorias todavía"
        rowKey={(m) => String(m.id)}
        actions={renderActions}
      /> : null}
      {onUpsert ? (
        <div className="client-memories__section">
          <Textarea
            label="Nueva memoria"
            placeholder="Escribe una memoria sobre este cliente…"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
          <div>
            <Button
              onClick={() => {
                onUpsert(draft);
                setDraft("");
              }}
              disabled={!draft.trim()}
            >
              Agregar memoria
            </Button>
          </div>
        </div>
      ) : null}
      {pendingRelations.length ? (
        <div className="client-memories__section">
          <h3>Relaciones pendientes</h3>
          {pendingRelations.map((pending) => (
            <article key={pending.id} className="client-memories__relation">
              <strong>{pending.memory_a.titulo} · {pending.memory_b.titulo}</strong>
              <p>{pending.memory_a.contenido}</p>
              <p>{pending.memory_b.contenido}</p>
              <p>Propuesta: {pending.relation} · Confianza: {pending.confidence}</p>
              <p>Motivo: {pending.reason ?? "—"}</p>
              {onResolveRelation ? (
                <div className="client-memories__relation-actions">
                  {(["supersedes", "conflicts", "related", "compatible", "scoped", "not_conflict"] as const).map((relation) => (
                    <Button
                      key={relation}
                      variant="secondary"
                      disabled={resolvingId !== null}
                      onClick={() => {
                        setResolvingId(pending.id);
                        void Promise.resolve(onResolveRelation(pending.id, relation)).finally(() => setResolvingId(null));
                      }}
                    >
                      {relation}
                    </Button>
                  ))}
                </div>
              ) : null}
            </article>
          ))}
        </div>
      ) : null}
  </>;
  return bare ? content : <Card title={compact ? undefined : "Memorias del cliente"} className={compact ? "client-ficha__memory-card" : ""}>{content}</Card>;
}

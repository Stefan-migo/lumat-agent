import { useCallback, useEffect, useRef, useState } from "react";
import { deleteAssistantMemory, listAssistantMemories } from "../../api";
import type { AssistantMemory, AssistantProjectMemories } from "../../types";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { EmptyState } from "../shared/EmptyState";
import { StateMessage } from "../shared/StateMessage";
import { memoryTypeLabel, memoryTypeTone } from "../shared/toneMaps";
import "./UserMemories.css";

function formatDate(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("es-CL", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).replace(/\./g, "");
}

function MemoryRows({ memories, deletingId, onDelete }: { memories: AssistantMemory[]; deletingId: number | null; onDelete: (memory: AssistantMemory) => void }) {
  return <ul className="user-memories__list">
    {memories.map((memory) => <li key={memory.id}>
      <article className="user-memories__item">
        <div className="user-memories__copy">
          <h3>{memory.titulo || "Sin título"}</h3>
          <p>{memory.contenido}</p>
          <div className="user-memories__metadata"><Badge tone={memoryTypeTone(memory.tipo)}>{memoryTypeLabel(memory.tipo)}</Badge><time dateTime={memory.created_at ?? undefined}>{formatDate(memory.created_at)}</time></div>
        </div>
        <Button variant="secondary" disabled={deletingId !== null} onClick={() => onDelete(memory)}>{deletingId === memory.id ? "Eliminando…" : "Eliminar"}</Button>
      </article>
    </li>)}
  </ul>;
}

export function UserMemories({ projectSlug, projectName, refreshKey = 0 }: { projectSlug?: string; projectName?: string; refreshKey?: number }) {
  const [memories, setMemories] = useState<AssistantMemory[]>([]);
  const [project, setProject] = useState<AssistantProjectMemories | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  // A slow answer for a project the owner already left must not paint under the new one.
  const requestRef = useRef(0);
  // A delete that fails while a reload is in flight must keep its alert: the reload that
  // started before it cannot clear an error it never saw.
  const deleteFailuresRef = useRef(0);

  const loadMemories = useCallback(async () => {
    const request = requestRef.current + 1;
    const failuresAtStart = deleteFailuresRef.current;
    requestRef.current = request;
    setState("loading");
    try {
      const result = await listAssistantMemories(projectSlug);
      if (requestRef.current !== request) return;
      setMemories(result.memories);
      setProject(result.project ?? null);
      if (deleteFailuresRef.current === failuresAtStart) setDeleteError(null);
      setState("ready");
    } catch {
      if (requestRef.current !== request) return;
      setState("error");
    }
  }, [projectSlug]);

  // Reopening remounts this component (the dialog only renders it while open), and a
  // project change or a committed memory change refetches in place: no page reload.
  useEffect(() => { void loadMemories(); }, [loadMemories, refreshKey]);

  const deleteMemory = async (memory: AssistantMemory) => {
    setDeletingId(memory.id);
    setDeleteError(null);
    try {
      await deleteAssistantMemory(memory.id);
      setMemories((current) => current.filter((item) => item.id !== memory.id));
      setProject((current) => current ? { ...current, memories: current.memories.filter((item) => item.id !== memory.id) } : current);
    } catch {
      deleteFailuresRef.current += 1;
      setDeleteError("No pudimos eliminar esta memoria. Inténtalo nuevamente.");
    } finally {
      setDeletingId(null);
    }
  };

  const activeProjectName = project?.name ?? projectName ?? projectSlug;
  const projectRows = project?.memories ?? [];

  return <Card title="Memoria" className="user-memories">
    {state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando tus memorias" /> : null}
    {state === "error" ? <><StateMessage tone="danger" role="alert" title="No pudimos cargar tus memorias" /><Button variant="secondary" onClick={() => void loadMemories()}>Reintentar</Button></> : null}
    {deleteError ? <StateMessage tone="danger" role="alert" title={deleteError} /> : null}
    {state === "ready" ? <>
      <section aria-label="Memorias sobre ti">
        <h3>Sobre ti</h3>
        {memories.length === 0
          ? <EmptyState title="Sin memorias todavía" description="Cuando el asistente recuerde algo sobre ti, podrás revisarlo aquí." />
          : <MemoryRows memories={memories} deletingId={deletingId} onDelete={(memory) => void deleteMemory(memory)} />}
      </section>
      <section aria-label={activeProjectName ? `Memorias del proyecto ${activeProjectName}` : "Memorias del proyecto"}>
        <h3>{activeProjectName ? `Memorias del proyecto · ${activeProjectName}` : "Memorias del proyecto"}</h3>
        {!projectSlug
          ? <EmptyState title="Sin proyecto activo" description="Selecciona un proyecto para ver sus memorias." />
          : projectRows.length === 0
            ? <EmptyState title="Sin memorias del proyecto todavía" description="Cuando el asistente recuerde algo sobre este proyecto, podrás revisarlo aquí." />
            : <MemoryRows memories={projectRows} deletingId={deletingId} onDelete={(memory) => void deleteMemory(memory)} />}
      </section>
    </> : null}
  </Card>;
}

import { useCallback, useState } from "react";
import { ChevronDown, ChevronUp, FileText, Globe, Info, Lock, Puzzle } from "lucide-react";
import { listGlobalSkills } from "../../api";
import type { GlobalSkill } from "../../types";
import { useAsyncData } from "../../hooks/useAsyncData";
import { Badge } from "../primitives/Badge";
import { Button } from "../primitives/Button";
import { Card } from "../primitives/Card";
import { Icon } from "../primitives/Icon";
import { SearchInput } from "../primitives/SearchInput";
import { EmptyState } from "../shared/EmptyState";
import { Markdown } from "../shared/Markdown";
import { StateMessage } from "../shared/StateMessage";

function SkillContent({ body }: { body: string | null }) {
  return <div className="project-skills__content">
    <div className="project-skills__content-head">
      <Icon icon={FileText} />
      <div className="project-skills__content-copy"><strong>Contenido de la habilidad</strong><span>Vista de lectura</span></div>
    </div>
    <div className="project-skills__content-body">
      {body?.trim() ? <Markdown content={body} /> : <p className="project-skills__content-empty">Esta habilidad no tiene contenido cargado.</p>}
    </div>
  </div>;
}

/**
 * The agent owns its skills; this surface only shows them (S1, S16).
 *
 * Project skills were part of the retired project configuration: they are no longer
 * exposed by the API and nothing here can add, edit or remove one.
 */
export function ProjectSkills() {
  const load = useCallback(() => listGlobalSkills(), []);
  const catalog = useAsyncData(load, true);
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const query = filter.trim().toLocaleLowerCase("es-CL");
  const matches = (name: string, description: string) => !query || `${name} ${description}`.toLocaleLowerCase("es-CL").includes(query);
  const toggleOpen = (key: string) => setOpen((previous) => {
    const next = new Set(previous);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  });

  const globalSkills = catalog.data?.skills ?? [];
  const visibleGlobal = globalSkills.filter((skill) => matches(skill.name, skill.description));

  const renderGlobal = (skill: GlobalSkill) => {
    const key = `global:${skill.name}`;
    const isOpen = open.has(key);
    return <li className="project-skills__item" key={key}>
      <div className="project-skills__row">
        <button type="button" className="project-skills__summary" aria-expanded={isOpen} onClick={() => toggleOpen(key)}>
          <span className="project-skills__tile" aria-hidden="true"><Icon icon={Puzzle} /></span>
          <span className="project-skills__copy"><strong>{skill.name}</strong><span>{skill.description}</span></span>
          <span className="project-skills__meta">
            <Badge tone="neutral"><Icon icon={Globe} size="sm" /> Global</Badge>
            <Badge tone="neutral"><Icon icon={Lock} size="sm" /> Solo lectura</Badge>
            <Icon icon={isOpen ? ChevronUp : ChevronDown} size="sm" />
          </span>
        </button>
      </div>
      {isOpen ? <SkillContent body={skill.body} /> : null}
    </li>;
  };

  return <div className="project-skills">
    <SearchInput aria-label="Buscar habilidad" placeholder="Buscar habilidad por nombre o descripción…" onSearch={setFilter} />

    <Card title="Catálogo global" description="Habilidades globales de solo lectura." headerAction={<Badge>{globalSkills.length}</Badge>}>
      {catalog.state === "loading" ? <StateMessage tone="info" role="status" spinner title="Cargando catálogo global" /> : null}
      {catalog.state === "error" ? <><StateMessage tone="danger" role="alert" title="No pudimos cargar el catálogo global" /><Button variant="secondary" onClick={catalog.retry}>Reintentar</Button></> : null}
      {catalog.state === "denied" ? <StateMessage tone="danger" role="alert" title="No tienes permiso para ver el catálogo global." /> : null}
      {catalog.state === "ready" ? (visibleGlobal.length === 0
        ? <EmptyState title={globalSkills.length ? "Sin coincidencias" : "Catálogo global vacío"} description={globalSkills.length ? "No hay habilidades que coincidan con la búsqueda." : "No hay habilidades globales disponibles."} />
        : <ul className="project-skills__list">{visibleGlobal.map(renderGlobal)}</ul>) : null}
    </Card>

    <p className="projects-page__note"><Icon icon={Info} size="sm" />Las habilidades del agente se consultan aquí; el proyecto no las define.</p>
  </div>;
}

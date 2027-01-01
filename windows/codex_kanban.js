"use strict";

const lanes = {
    waiting: "waiting",
    working: "working",
    finished: "finished",
    error: "problems",
    interrupted: "problems",
    idle: "idle",
    unknown: "unverified",
};
const labels = {
    approval: "Espera aprobación",
    input: "Espera una respuesta",
    error: "Error de ejecución",
    interrupted: "Turno interrumpido",
    idle: "Sesión inactiva",
    open: "Turno abierto · actividad sin confirmar",
    local_process: "Turno abierto · proceso activo",
    local_log_missing: "Registro local no disponible",
    local_turn_missing: "El registro no contiene un estado de turno legible",
    local_start_missing: "Turno abierto · hora de inicio no disponible",
    cloud_not_loaded: "Sesión no cargada en Codex Cloud",
    cloud_status_unknown: "Codex Cloud no informó un estado reconocido",
    unavailable: "Estado sin verificar",
};
const effortLabels = new Map([
    ["none", "ninguno"], ["minimal", "mínimo"], ["low", "bajo"],
    ["medium", "medio"], ["high", "alto"], ["xhigh", "muy alto"], ["ultra", "ultra"],
]);
const sources = {
    starting: "Leyendo sesiones locales…",
    live: "Codex en vivo · historial reciente",
    local: "Historial local",
    unavailable: "No se pudieron leer las sesiones locales",
};
const localConnections = {
    socket_missing: "sin App Server compartido",
    cli_missing: "Codex CLI fuera de PATH",
    proxy_failed: "App Server: sin respuesta válida",
};
const cloudSources = {
    connecting: "Conectando a Codex Cloud…",
    connected: "Nube conectada",
    partial: "Nube: listado parcial",
    login_required: "Nube: requiere una sesión de Codex CLI con cuenta de ChatGPT",
    access_denied: "Nube: acceso denegado para esta cuenta",
    dependencies_required: "Nube: faltan los componentes de la integración",
    timeout: "Nube: tiempo de espera agotado",
    rate_limited: "Nube: límite de solicitudes alcanzado",
    unsupported: "Nube: el servicio no admite esta consulta",
    request_rejected: "Nube: el servicio rechazó la consulta",
    invalid_response: "Nube: respuesta incompatible",
    proxy_error: "Nube: error del proxy de red",
    tls_error: "Nube: error de conexión TLS",
    dns_error: "Nube: error de resolución DNS",
    network_unavailable: "Nube: no se pudo conectar al servicio",
    service_error: "Nube: error del servicio",
};
const clock = new Intl.DateTimeFormat("es", { dateStyle: "short", timeStyle: "short" });
const source = document.getElementById("source");
const sections = [...document.querySelectorAll("main section, main details")];
const native = document.body.dataset.native === "true";

if (location.pathname === "/panel") {
    document.title = "Spyhop panel";
    document.body.classList.add("panel");
}

function node(tag, value) {
    const element = document.createElement(tag);
    element.textContent = value;
    return element;
}

function card(session) {
    const element = document.createElement("article");
    const heading = node("h3", session.title);
    if (session.origin !== "cloud" || session.hasLocalChat) {
        const link = node("a", session.title);
        link.className = "card-link";
        link.title = "Abrir chat en Codex";
        link.href = "codex://threads/" + encodeURIComponent(session.id);
        if (native) {
            link.addEventListener("click", async event => {
                event.preventDefault();
                const error = document.getElementById("open-thread-error");
                try {
                    error.hidden = await window.pywebview.api.open_thread(session.id);
                } catch {
                    error.hidden = false;
                }
            });
        }
        heading.replaceChildren(link);
    }
    element.append(heading);
    if (session.model || session.effort || session.fast === true) {
        const effort = session.effort && `Esfuerzo ${effortLabels.get(session.effort) || session.effort}`;
        const settings = node("p", [session.model, effort].filter(Boolean).join(" · "));
        settings.className = "model-settings";
        if (session.fast === true) {
            const fast = node("span", "⚡");
            fast.className = "fast-mode";
            fast.setAttribute("role", "img");
            fast.setAttribute("aria-label", "Modo rápido");
            fast.title = "Modo rápido";
            settings.append(fast);
        }
        element.append(settings);
    }
    const reason = labels[session.evidence] || labels[session.status];
    if (reason) {
        const detail = node("p", reason);
        detail.className = "reason";
        element.append(detail);
    }
    const when = session.updated ? clock.format(new Date(session.updated * 1000)) : "";
    const location = session.origin === "cloud" ? "Nube" : "";
    const summary = [location, session.project, when].filter(Boolean).join(" · ");
    if (summary) {
        element.append(node("p", summary));
    }
    return element;
}

function render(state) {
    const label = [sources[state.source], localConnections[state.localConnection], cloudSources[state.cloud]]
        .filter(Boolean).join(" · ");
    if (source.textContent !== label) {
        source.textContent = label;
    }
    const control = document.getElementById("cloud-enabled");
    if (!control.disabled && typeof state.cloudEnabled === "boolean") {
        control.checked = state.cloudEnabled;
    }
    for (const section of sections) {
        const sessions = state.sessions.filter(session => lanes[session.status] === section.id);
        section.querySelector("span").textContent = sessions.length;
        const target = section.querySelector(".cards");
        if (sessions.length) {
            target.replaceChildren(...sessions.map(card));
        } else {
            const empty = node("p", "Ninguna");
            empty.className = "empty";
            target.replaceChildren(empty);
        }
    }
}

let previous = "";
async function refresh(load) {
    try {
        const state = await load();
        const data = JSON.stringify(state);
        if (data !== previous) {
            render(state);
            previous = data;
        }
    } catch {
        if (previous !== "offline") {
            render({ source: "unavailable", sessions: [] });
            previous = "offline";
        }
    } finally {
        setTimeout(() => refresh(load), 3000);
    }
}

if (native) {
    window.addEventListener("pywebviewready", () => {
        const api = window.pywebview.api;
        const control = document.getElementById("cloud-enabled");
        document.getElementById("native-cloud").hidden = false;
        control.addEventListener("change", async () => {
            const enabled = control.checked;
            control.disabled = true;
            try {
                if (!await api.set_cloud(enabled)) {
                    control.checked = !enabled;
                    source.textContent = "No se pudo guardar la preferencia de Codex Cloud";
                    previous = "";
                }
            } catch {
                control.checked = !enabled;
                previous = "";
            } finally {
                control.disabled = false;
            }
        });
        refresh(() => api.snapshot());
    }, { once: true });
} else {
    refresh(async () => {
        const response = await fetch("/state.json", { cache: "no-store" });
        if (!response.ok) {
            throw new Error("Estado no disponible");
        }
        return response.json();
    });
}

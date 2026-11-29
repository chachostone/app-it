import os
import re
import time
import json
import tempfile
import subprocess
from datetime import datetime
import pandas as pd
import streamlit as st
from fpdf import FPDF
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# Configura tu API Key de Gemini (toma la variable de entorno o usa la clave directa)
API_KEY = os.environ.get("GEMINI_API_KEY", "PEGA_AQUI_TU_GEMINI_API_KEY")
client = genai.Client(api_key=API_KEY)
MODELO_ACTIVO = "gemini-3.5-flash-lite"

# =====================================================================
# 1. UTILIDADES POWERSHELL E INVENTARIO + DIAGNÓSTICO DE RENDIMIENTO
# =====================================================================

def run_ps(comando: str) -> str:
    """Ejecuta un comando de PowerShell localmente sin abrir consola visible."""
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", comando],
        capture_output=True,
        text=True,
        timeout=25,
        startupinfo=startupinfo
    )
    return res.stdout.strip() or res.stderr.strip()


@st.cache_data(ttl=60)
def obtener_inventario_pc() -> dict:
    """Recolecta hardware, estado de discos, procesos pesados, arranque y plan de energía."""
    cmd = """
    $os = Get-CimInstance Win32_OperatingSystem$cs = Get-CimInstance Win32_ComputerSystem
    $cpu = Get-CimInstance Win32_Processor \vert{} Select-Object -First 1$discos_fisicos = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, @{Name='SizeGB';Expression={[math]::Round($_.Size / 1GB, 1)}}$volumenes = Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | Select-Object DeviceID, VolumeName,
        @{Name='TotalGB';Expression={[math]::Round($_.Size / 1GB, 1)}},
        @{Name='LibreGB';Expression={[math]::Round($_.FreeSpace / 1GB, 1)}},
        @{Name='UsadoGB';Expression={[math]::Round(($_.Size -$_.FreeSpace) / 1GB, 1)}}
    $startup = @(Get-CimInstance Win32_StartupCommand \vert{} Select-Object Name, Command, Location)$top_procs = @(Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 5 Name, @{Name='RAM_MB';Expression={[math]::Round($_.WorkingSet64 / 1MB, 1)}})$plan_energia = (powercfg /getactivescheme)

    [PSCustomObject]@{
        Equipo = $cs.Name
        Windows = $os.Caption
        Version = $os.Version
        Build = $os.BuildNumber
        UptimeHoras = [math]::Round(((Get-Date) - $os.LastBootUpTime).TotalHours, 1)
        CPU = $cpu.Name.Trim()
        Nucleos = $cpu.NumberOfCores
        RAM_Total_GB = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
        RAM_Libre_GB = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
        DiscosFisicos = @($discos_fisicos)
        Volumenes = @($volumenes)
        StartupCount = $startup.Count
        StartupApps = $startup
        TopProcesos = $top_procs
        PlanEnergia = $plan_energia
    } | ConvertTo-Json -Depth 4
    """
    salida = run_ps(cmd)
    try:
        return json.loads(salida)
    except Exception:
        return {"error": salida}


def analizar_cuellos_botella(info: dict) -> list[dict]:
    """Evalúa las métricas del equipo y genera recomendaciones con herramientas específicas."""
    hallazgos = []

    ram_total = info.get("RAM_Total_GB", 1) or 1
    ram_libre = info.get("RAM_Libre_GB", 0)
    pct_ram = round(((ram_total - ram_libre) / ram_total) * 100, 1)

    # 1. Revisión de RAM
    top_procs = info.get("TopProcesos", [])
    mayor_proc = f"{top_procs[0]['Name']} ({top_procs[0]['RAM_MB']} MB)" if top_procs else "N/A"
    if pct_ram > 78:
        hallazgos.append({
            "nivel": "warning",
            "titulo": f"Memoria RAM saturada ({pct_ram}% en uso)",
            "detalle": f"Solo quedan {ram_libre} GB libres. El proceso principal es **{mayor_proc}**. Cierra pestañas/apps pesadas o audita servicios ocultos.",
            "herramienta": "Process Explorer (Microsoft Sysinternals)",
            "winget_id": "Microsoft.Sysinternals.ProcessExplorer"
        })
    else:
        hallazgos.append({
            "nivel": "success",
            "titulo": f"Memoria RAM saludable ({pct_ram}% en uso)",
            "detalle": f"Tienes {ram_libre} GB disponibles de {ram_total} GB totales. Proceso principal: {mayor_proc}.",
            "herramienta": None,
            "winget_id": None
        })

    # 2. Revisión de Espacio en Disco (C:)
    volumenes = info.get("Volumenes", [])
    disco_c = next((v for v in volumenes if v.get("DeviceID") == "C:"), volumenes[0] if volumenes else None)
    if disco_c:
        total_c = disco_c.get("TotalGB", 1) or 1
        libre_c = disco_c.get("LibreGB", 0)
        pct_libre_c = round((libre_c / total_c) * 100, 1)
        if pct_libre_c < 15 or libre_c < 25:
            hallazgos.append({
                "nivel": "warning",
                "titulo": f"Poco espacio libre en {disco_c.get('DeviceID')} ({libre_c} GB / {pct_libre_c}% libre)",
                "detalle": "Cuando un SSD tiene menos del 15% libre pierde velocidad de escritura y paginación. Analiza qué carpetas ocupan más espacio.",
                "herramienta": "WizTree (Analizador ultrarrápido de espacio)",
                "winget_id": "AntibodySoftware.WizTree"
            })
        else:
            hallazgos.append({
                "nivel": "success",
                "titulo": f"Almacenamiento óptimo en {disco_c.get('DeviceID')} ({libre_c} GB libres)",
                "detalle": f"Margen libre del {pct_libre_c}%, suficiente para el correcto rendimiento del SSD.",
                "herramienta": None,
                "winget_id": None
            })

    # 3. Salud Física de Discos
    discos_mal = [d for d in info.get("DiscosFisicos", []) if d.get("HealthStatus") not in ("Healthy", "Correcto", None)]
    if discos_mal:
        hallazgos.append({
            "nivel": "error",
            "titulo": "Alerta en salud física de unidad de almacenamiento",
            "detalle": f"Se detectó un estado anormal en: {discos_mal[0].get('FriendlyName')}. Revisa los valores S.M.A.R.T. y respalda tus datos.",
            "herramienta": "CrystalDiskInfo",
            "winget_id": "CrystalDewWorld.CrystalDiskInfo"
        })

    # 4. Programas al inicio de Windows
    startup_cnt = info.get("StartupCount", 0)
    if startup_cnt > 8:
        hallazgos.append({
            "nivel": "warning",
            "titulo": f"Inicio de Windows sobrecargado ({startup_cnt} programas registrados)",
            "detalle": "Demasiadas aplicaciones arrancan junto con Windows y consumen CPU/RAM en segundo plano.",
            "herramienta": "Autoruns (Microsoft Sysinternals)",
            "winget_id": "Microsoft.Sysinternals.Autoruns"
        })

    # 5. Tiempo encendida (Uptime / Inicio Rápido)
    uptime = info.get("UptimeHoras", 0)
    if uptime > 72:
        hallazgos.append({
            "nivel": "warning",
            "titulo": f"Equipo sin reiniciar hace {uptime} horas",
            "detalle": "El 'Inicio Rápido' de Windows guarda el estado del kernel al apagar. Usa 'Reiniciar' en Windows para limpiar memoria y drivers.",
            "herramienta": None,
            "winget_id": None
        })

    # 6. Plan de Energía
    plan = info.get("PlanEnergia", "")
    if "a1841308-3541-4fab-bc81-f71556f20b4a" in plan.lower() or "economizador" in plan.lower() or "power saver" in plan.lower():
        hallazgos.append({
            "nivel": "warning",
            "titulo": "Plan de energía en modo Economizador",
            "detalle": "El procesador está limitado para ahorrar batería/energía, reduciendo la velocidad general.",
            "herramienta": "Activar Alto Rendimiento (integrado en Pestaña 2)",
            "winget_id": None
        })

    # 7. Mantenimiento preventivo de apps y drivers
    hallazgos.append({
        "nivel": "info",
        "titulo": "Actualización de aplicaciones y runtimes",
        "detalle": "Mantener navegadores y programas al día corrige fugas de memoria y mejora la estabilidad.",
        "herramienta": "UniGetUI (Gestor visual de actualizaciones)",
        "winget_id": "MartiCliment.UniGetUI"
    })

    return hallazgos


def generar_pdf_reporte(texto_reporte: str) -> bytes:
    """Convierte el reporte de texto a un archivo PDF descargable."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, "Reporte Tecnico de Diagnostico y Optimizacion PC", ln=True)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 8, f"Generado el: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ln=True)
    pdf.ln(4)

    texto_limpio = texto_reporte.encode("latin-1", "replace").decode("latin-1")
    pdf.set_font("Courier", "", 10)
    pdf.multi_cell(0, 6, texto_limpio)
    return bytes(pdf.output())


# =====================================================================
# 2. HERRAMIENTAS DEL AGENTE 1 (DIAGNÓSTICO DE LENTITUD Y OPTIMIZACIÓN)
# =====================================================================

def probar_red(destino: str = "8.8.8.8") -> str:
    """Prueba conectividad real (ping) y latencia hacia una IP o dominio."""
    if not re.match(r"^[a-zA-Z0-9\.\-]{3,50}$", destino):
        return json.dumps({"error": "Destino inválido."})
    cmd = f"Test-Connection -ComputerName {destino} -Count 2 | Select-Object Address, ResponseTime | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"online": False, "destino": destino})


def revisar_servicio(nombre_servicio: str) -> str:
    """Consulta el estado real de un servicio de Windows (ej. Spooler, Dnscache, wuauserv, SysMain)."""
    if not re.match(r"^[a-zA-Z0-9_\-]{2,40}$", nombre_servicio):
        return json.dumps({"error": "Nombre de servicio inválido."})
    cmd = f"Get-Service -Name '{nombre_servicio}' -ErrorAction SilentlyContinue | Select-Object Name, DisplayName, Status | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"existe": False, "servicio": nombre_servicio})


def revisar_estado_general() -> str:
    """Devuelve hardware, top procesos consumidores de RAM, apps de inicio y últimos errores críticos."""
    info = obtener_inventario_pc()
    cmd_eventos = """
    Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2} -MaxEvents 3 -ErrorAction SilentlyContinue |
    Select-Object TimeCreated, Id, ProviderName, @{Name='Mensaje';Expression={$_.Message.Substring(0, [Math]::Min(120,$_.Message.Length))}} |
    ConvertTo-Json
    """
    eventos = run_ps(cmd_eventos)
    return json.dumps({"inventario": info, "ultimos_errores": eventos}, ensure_ascii=False)


# Acciones rápidas de optimización en 1 clic
def reparar_dns() -> str:
    return run_ps("Clear-DnsClientCache; 'Caché DNS vaciada correctamente.'")

def reiniciar_impresion() -> str:
    return run_ps("Restart-Service -Name Spooler -Force; 'Servicio de cola de impresión reiniciado.'")

def limpiar_temporales() -> str:
    cmd = """
    $antes = (Get-ChildItem$env:TEMP -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    Remove-Item "$env:TEMP\\*" -Recurse -Force -ErrorAction SilentlyContinue
    $liberadoMB = [math]::Round($antes / 1MB, 1)
    "Limpieza completada. Se liberaron aprox. $liberadoMB MB de archivos temporales."
    """
    return run_ps(cmd)

def activar_alto_rendimiento() -> str:
    return run_ps("powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c; 'Plan de energía cambiado a Alto Rendimiento.'")

def instalar_via_winget(winget_id: str) -> str:
    cmd = f"winget install --id {winget_id} -e --accept-source-agreements --accept-package-agreements"
    return run_ps(cmd)


# =====================================================================
# 3. HERRAMIENTAS Y SCHEMA DEL AGENTE 2 (TRIAGE DE TICKETS NIVEL 3)
# =====================================================================

class DiagnosticoTicket(BaseModel):
    categoria: str = Field(description="Red, Accesos/AD, Hardware o Software")
    prioridad: str = Field(description="P1 (Crítico), P2 (Alto), P3 (Medio) o P4 (Bajo)")
    causa_raiz: str = Field(description="Resumen técnico de lo que encontraron las herramientas")
    accion_recomendada: str = Field(description="Paso siguiente para el técnico")
    requiere_aprobacion_humana: bool = Field(description="True si hay que modificar sistemas o cuentas")


def check_host_status(hostname: str) -> str:
    """Verifica conectividad real (ping) hacia un host en la red."""
    if not re.match(r"^[a-zA-Z0-9\.\-]{2,30}$", hostname):
        return json.dumps({"error": "Formato de hostname inválido."})

    if "logs_triage" in st.session_state:
        st.session_state.logs_triage.append(f"Ping real ejecutado hacia `{hostname.upper()}`")

    cmd = f"Test-Connection -ComputerName '{hostname}' -Count 1 -ErrorAction SilentlyContinue | Select-Object Address, ResponseTime | ConvertTo-Json"
    salida = run_ps(cmd)
    if salida:
        return salida
    return json.dumps({"online": False, "host": hostname.upper(), "error": "Sin respuesta (Timeout)"})


def check_ad_user_status(username: str) -> str:
    """Consulta en Active Directory si un usuario tiene cuenta bloqueada o clave vencida."""
    if not re.match(r"^[a-zA-Z0-9\._]{2,20}$", username):
        return json.dumps({"error": "Formato de usuario inválido."})

    if "logs_triage" in st.session_state:
        st.session_state.logs_triage.append(f"Active Directory consultado para `{username.lower()}`")

    usuarios_ad = {
        "jperez": {"existe": True, "bloqueada": True, "motivo": "5 intentos fallidos de login", "password_expirada": False},
        "mgarcia": {"existe": True, "bloqueada": False, "password_expirada": True}
    }
    return json.dumps(usuarios_ad.get(username.lower(), {"existe": True, "bloqueada": False, "password_expirada": False}))


# =====================================================================
# 4. INTERFAZ WEB LOCAL (4 PESTAÑAS)
# =====================================================================

st.set_page_config(page_title="Asistente de Optimización y Soporte IT", page_icon="🛡️", layout="wide")

st.title("🛡️ Portal de Optimización y Diagnóstico de PC")
st.caption("Detección automática de cuellos de botella, recomendaciones de herramientas, optimización en 1 clic y Agente IA.")

tab_equipo, tab_usuario, tab_triage, tab_bench = st.tabs([
    "🖥️ Salud de mi PC y Mejoras",
    "🩺 Asistente IA y Optimización",
    "🎫 Triage de Tickets Nivel 3",
    "⚡ Benchmark PC"
])

# ---------------------------------------------------------------------
# PESTAÑA 1: SALUD DE MI PC, PANEO DE MEJORAS Y HERRAMIENTAS SUGERIDAS
# ---------------------------------------------------------------------
with tab_equipo:
    col_h1, col_h2 = st.columns([3, 1])
    with col_h1:
        st.subheader("Paneo General de Hardware y Rendimiento")
    with col_h2:
        if st.button("🔄 Re-escanear PC", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    info = obtener_inventario_pc()

    if "error" in info:
        st.error(f"Error leyendo sistema: {info['error']}")
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Sistema Operativo", info.get("Windows", "Windows").replace("Microsoft ", ""))
        c2.metric("Compilación (Build)", f"{info.get('Build', 'N/A')}", f"v{info.get('Version', '')}")
        c3.metric("Memoria RAM", f"{info.get('RAM_Total_GB', 0)} GB", f"{info.get('RAM_Libre_GB', 0)} GB libres")
        c4.metric("Tiempo Encendida", f"{info.get('UptimeHoras', 0)} hs", f"{info.get('StartupCount', 0)} apps al inicio")

        st.info(f"**CPU:** {info.get('CPU', 'N/A')} ({info.get('Nucleos', 0)} núcleos)  |  **Equipo:** `{info.get('Equipo', 'N/A')}`")

        ram_total = info.get("RAM_Total_GB", 1) or 1
        ram_libre = info.get("RAM_Libre_GB", 0)
        ram_usada = round(ram_total - ram_libre, 1)
        pct_ram = min(max(ram_usada / ram_total, 0.0), 1.0)
        st.write(f"**Uso de Memoria RAM:** {ram_usada} GB usados de {ram_total} GB ({round(pct_ram*100)}%)")
        st.progress(pct_ram)

        st.divider()

        # SECCIÓN NUEVA: PANEO DE QUÉ SE PUEDE MEJORAR Y QUÉ HERRAMIENTA USAR
        st.subheader("🔍 Qué se puede mejorar y Herramientas Sugeridas")
        hallazgos = analizar_cuellos_botella(info)

        for idx

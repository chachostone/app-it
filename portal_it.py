import os
import re
import platform
import psutil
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

client = genai.Client()
MODELO_ACTIVO = "gemini-3.5-flash-lite"

# Script recolector embebido para descarga directa desde la web
SCRIPT_RECOLECTOR_PS1 = r"""$ErrorActionPreference = "SilentlyContinue"
Write-Host "Recolectando inventario de hardware y estado del sistema..." -ForegroundColor Cyan

$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1

$discos_fisicos = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, @{Name='SizeGB';Expression={[math]::Round($_.Size / 1GB, 1)}}
$volumenes = Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | Select-Object DeviceID, VolumeName,
    @{Name='TotalGB';Expression={[math]::Round($_.Size / 1GB, 1)}},
    @{Name='LibreGB';Expression={[math]::Round($_.FreeSpace / 1GB, 1)}},
    @{Name='UsadoGB';Expression={[math]::Round(($_.Size - $_.FreeSpace) / 1GB, 1)}}

$ping_google = Test-Connection -ComputerName 8.8.8.8 -Count 2
$red_ok = ($null -ne $ping_google)
$latencia = if ($red_ok) { [math]::Round(($ping_google | Measure-Object -Property ResponseTime -Average).Average, 1) } else { $null }

$servicios = Get-Service -Name "Spooler", "Dnscache", "wuauserv" | Select-Object Name, DisplayName, @{Name='Status';Expression={$_.Status.ToString()}}
$eventos = Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2} -MaxEvents 5 |
    Select-Object @{Name='Fecha';Expression={$_.TimeCreated.ToString("yyyy-MM-dd HH:mm:ss")}}, Id, ProviderName, @{Name='Mensaje';Expression={$_.Message.Substring(0, [Math]::Min(150, $_.Message.Length))}}

$reporte = [PSCustomObject]@{
    FechaRecoleccion = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Equipo           = $cs.Name
    Windows          = $os.Caption
    Version          = $os.Version
    Build            = $os.BuildNumber
    UptimeHoras      = [math]::Round(((Get-Date) - $os.LastBootUpTime).TotalHours, 1)
    CPU              = $cpu.Name.Trim()
    Nucleos          = $cpu.NumberOfCores
    RAM_Total_GB     = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
    RAM_Libre_GB     = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
    DiscosFisicos    = @($discos_fisicos)
    Volumenes        = @($volumenes)
    Red              = @{ Online = $red_ok; Destino = "8.8.8.8"; LatenciaMs = $latencia }
    Servicios        = @($servicios)
    UltimosErrores   = @($eventos)
}

$ruta_salida = Join-Path ([Environment]::GetFolderPath("Desktop")) "diagnostico_$($cs.Name).json"
$reporte | ConvertTo-Json -Depth 5 | Out-File -FilePath $ruta_salida -Encoding utf8
Write-Host "Archivo generado en: $ruta_salida" -ForegroundColor Green
Start-Sleep -Seconds 3
"""

# =====================================================================
# 1. UTILIDADES POWERSHELL E INVENTARIO DE PC
# =====================================================================

def run_ps(comando: str) -> str:
    """Ejecuta un comando de PowerShell de forma segura y devuelve la salida."""
    if platform.system() != "Windows":
        return ""
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", comando],
        capture_output=True,
        text=True,
        timeout=15
    )
    return res.stdout.strip() or res.stderr.strip()


@st.cache_data(ttl=60)
def obtener_inventario_host() -> dict:
    """Recolecta hardware del host donde corre Streamlit (Windows local o Cloud Linux)."""
    if platform.system() != "Windows":
        mem = psutil.virtual_memory()
        disco = psutil.disk_usage("/")
        uptime_hs = round((time.time() - psutil.boot_time()) / 3600, 1)
        total_gb = round(disco.total / (1024**3), 1)
        libre_gb = round(disco.free / (1024**3), 1)
        usado_gb = round(disco.used / (1024**3), 1)

        return {
            "Equipo": platform.node() or "streamlit-cloud-host",
            "Windows": f"{platform.system()} {platform.release()} (Servidor Cloud)",
            "Version": platform.python_version(),
            "Build": platform.machine(),
            "UptimeHoras": uptime_hs,
            "CPU": platform.processor() or "Virtual CPU (Streamlit Cloud)",
            "Nucleos": psutil.cpu_count(logical=True) or 1,
            "RAM_Total_GB": round(mem.total / (1024**3), 1),
            "RAM_Libre_GB": round(mem.available / (1024**3), 1),
            "DiscosFisicos": [
                {
                    "FriendlyName": "Cloud Virtual Volume",
                    "MediaType": "SSD / NVMe",
                    "HealthStatus": "Healthy",
                    "SizeGB": total_gb
                }
            ],
            "Volumenes": [
                {
                    "DeviceID": "/",
                    "VolumeName": "Root Cloud",
                    "TotalGB": total_gb,
                    "LibreGB": libre_gb,
                    "UsadoGB": usado_gb
                }
            ]
        }

    cmd = """
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $discos_fisicos = Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, @{Name='SizeGB';Expression={[math]::Round($_.Size / 1GB, 1)}}
    $volumenes = Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | Select-Object DeviceID, VolumeName,
        @{Name='TotalGB';Expression={[math]::Round($_.Size / 1GB, 1)}},
        @{Name='LibreGB';Expression={[math]::Round($_.FreeSpace / 1GB, 1)}},
        @{Name='UsadoGB';Expression={[math]::Round(($_.Size - $_.FreeSpace) / 1GB, 1)}}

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
    } | ConvertTo-Json -Depth 4
    """
    salida = run_ps(cmd)
    try:
        return json.loads(salida)
    except Exception:
        return {"error": salida}


def obtener_datos_activos() -> dict:
    """Devuelve el JSON cargado por el usuario si existe, o el inventario del host."""
    if "datos_cliente_json" in st.session_state and st.session_state.datos_cliente_json:
        return st.session_state.datos_cliente_json
    return obtener_inventario_host()


def generar_pdf_reporte(texto_reporte: str) -> bytes:
    """Convierte el reporte de texto a un archivo PDF descargable."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, "Reporte Tecnico de Diagnostico IT", ln=True)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 8, f"Generado el: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ln=True)
    pdf.ln(4)

    texto_limpio = texto_reporte.encode("latin-1", "replace").decode("latin-1")
    pdf.set_font("Courier", "", 10)
    pdf.multi_cell(0, 6, texto_limpio)
    return bytes(pdf.output())


# =====================================================================
# 2. HERRAMIENTAS DEL AGENTE 1 (SOPORTE LOCAL O VÍA JSON DEL CLIENTE)
# =====================================================================

def probar_red(destino: str = "8.8.8.8") -> str:
    """Prueba conectividad (ping) y latencia desde el JSON cargado o equipo local."""
    datos_json = st.session_state.get("datos_cliente_json")
    if datos_json and "Red" in datos_json:
        return json.dumps(datos_json["Red"], ensure_ascii=False)

    if not re.match(r"^[a-zA-Z0-9\.\-]{3,50}$", destino):
        return json.dumps({"error": "Destino inválido."})
    cmd = f"Test-Connection -ComputerName {destino} -Count 2 | Select-Object Address, ResponseTime | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"online": False, "destino": destino, "nota": "Sube el JSON de tu PC para ver la conectividad real del cliente."})


def revisar_servicio(nombre_servicio: str) -> str:
    """Consulta el estado de un servicio de Windows (ej. Spooler, Dnscache, wuauserv)."""
    datos_json = st.session_state.get("datos_cliente_json")
    if datos_json and "Servicios" in datos_json:
        for srv in datos_json["Servicios"]:
            if srv.get("Name", "").lower() == nombre_servicio.lower():
                return json.dumps(srv, ensure_ascii=False)
        return json.dumps({"servicio": nombre_servicio, "servicios_recolectados": datos_json["Servicios"]}, ensure_ascii=False)

    if not re.match(r"^[a-zA-Z0-9_\-]{2,40}$", nombre_servicio):
        return json.dumps({"error": "Nombre de servicio inválido."})
    cmd = f"Get-Service -Name '{nombre_servicio}' -ErrorAction SilentlyContinue | Select-Object Name, DisplayName, Status | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"existe": False, "servicio": nombre_servicio, "nota": "Sube el JSON de tu PC para auditar servicios de Windows."})


def revisar_estado_general() -> str:
    """Devuelve uso actual de CPU, RAM, discos y últimos errores críticos de Windows."""
    datos_json = st.session_state.get("datos_cliente_json")
    if datos_json:
        return json.dumps({
            "inventario": datos_json,
            "ultimos_errores": datos_json.get("UltimosErrores", [])
        }, ensure_ascii=False)

    info = obtener_inventario_host()
    cmd_eventos = """
    Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2} -MaxEvents 3 -ErrorAction SilentlyContinue |
    Select-Object TimeCreated, Id, ProviderName, @{Name='Mensaje';Expression={$_.Message.Substring(0, [Math]::Min(120, $_.Message.Length))}} |
    ConvertTo-Json
    """
    eventos = run_ps(cmd_eventos)
    return json.dumps({"inventario": info, "ultimos_errores": eventos or "Sin eventos Windows (Entorno Cloud)"}, ensure_ascii=False)


def reparar_dns() -> str:
    res = run_ps("Clear-DnsClientCache; 'Caché DNS vaciada correctamente.'")
    return res if res else "Ejecuta 'ipconfig /flushdns' en tu PC Windows (acción remota bloqueada por navegador)."

def reiniciar_impresion() -> str:
    res = run_ps("Restart-Service -Name Spooler -Force; 'Servicio de cola de impresión reiniciado.'")
    return res if res else "Ejecuta 'Restart-Service Spooler' en tu PC Windows (acción remota bloqueada por navegador)."

def limpiar_temporales() -> str:
    cmd = """
    $antes = (Get-ChildItem $env:TEMP -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    Remove-Item "$env:TEMP\\*" -Recurse -Force -ErrorAction SilentlyContinue
    $liberadoMB = [math]::Round($antes / 1MB, 1)
    "Limpieza completada. Se liberaron aprox. $liberadoMB MB de archivos temporales."
    """
    res = run_ps(cmd)
    return res if res else "Ejecuta el limpiador de temporales localmente en tu PC Windows."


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
    """Verifica conectividad y uptime de un equipo corporativo en la red."""
    if not re.match(r"^[A-Z0-9\-]{3,20}$", hostname.upper()):
        return json.dumps({"error": "Formato de hostname inválido."})

    if "logs_triage" in st.session_state:
        st.session_state.logs_triage.append(f"Ping / Uptime verificado en `{hostname.upper()}`")

    db_simulada = {
        "PC-FIN-04": {"online": True, "latencia_ms": 4, "uptime_dias": 12},
        "SRV-FILES-02": {"online": False, "latencia_ms": None, "error": "Request timed out"}
    }
    return json.dumps(db_simulada.get(hostname.upper(), {"online": True, "latencia_ms": 15, "uptime_dias": 2}))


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
# 4. INTERFAZ WEB UNIFICADA (SIDEBAR + 4 PESTAÑAS)
# =====================================================================

st.set_page_config(page_title="Portal Integral IT", page_icon="🛡️", layout="wide")

with st.sidebar:
    st.header("📥 Agente Cliente Windows")
    st.write("Para analizar tu propia PC desde la nube:")
    st.download_button(
        label="1️⃣ Descargar recolector_pc.ps1",
        data=SCRIPT_RECOLECTOR_PS1,
        file_name="recolector_pc.ps1",
        mime="text/plain",
        use_container_width=True
    )
    st.caption("Ejecútalo con clic derecho > *Ejecutar con PowerShell*. Creará un `.json` en tu Escritorio.")

    archivo_json = st.file_uploader("2️⃣ Sube el diagnóstico (.json)", type=["json"])
    if archivo_json is not None:
        try:
            contenido = json.load(archivo_json)
            if "Equipo" in contenido and "Windows" in contenido:
                st.session_state.datos_cliente_json = contenido
                st.success(f"Equipo cargado: `{contenido['Equipo']}`")
            else:
                st.error("El archivo JSON no tiene el formato del recolector.")
        except Exception as e:
            st.error(f"Error leyendo JSON: {e}")

    if st.session_state.get("datos_cliente_json"):
        if st.button("🗑️ Quitar JSON y volver al host", use_container_width=True):
            del st.session_state["datos_cliente_json"]
            st.rerun()

st.title("🛡️ Portal Integral de Soporte y Automatización IT")
st.caption("Autoservicio de diagnóstico local, inventario descargable y Agente Clasificador de Tickets Nivel 3.")

if st.session_state.get("datos_cliente_json"):
    d_cli = st.session_state.datos_cliente_json
    st.success(f"🖥️ Analizando datos reales del equipo remoto: **{d_cli.get('Equipo')}** (Recolectado el {d_cli.get('FechaRecoleccion', 'N/A')})")
elif platform.system() != "Windows":
    st.info("☁️ Estás viendo los recursos del contenedor en la nube. Descarga y sube el `.json` desde el menú lateral izquierdo para analizar tu PC Windows.")

tab_equipo, tab_usuario, tab_triage, tab_bench = st.tabs([
    "🖥️ Mi Equipo y Reportes",
    "🩺 Ayuda al Usuario (Agente Local)",
    "🎫 Triage de Tickets Nivel 3 (Agente AD/Red)",
    "⚡ Benchmark PC"
])

# ---------------------------------------------------------------------
# PESTAÑA 1: MI EQUIPO + DESCARGA TXT Y PDF
# ---------------------------------------------------------------------
with tab_equipo:
    col_h1, col_h2 = st.columns([3, 1])
    with col_h1:
        st.subheader("Inventario de Hardware y Sistema Operativo")
    with col_h2:
        if st.button("🔄 Refrescar Hardware", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    info = obtener_datos_activos()

    if "error" in info:
        st.error(f"Error leyendo sistema: {info['error']}")
    else:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Sistema Operativo", info.get("Windows", "Windows").replace("Microsoft ", ""))
        c2.metric("Compilación (Build)", f"{info.get('Build', 'N/A')}", f"v{info.get('Version', '')}")
        c3.metric("Memoria RAM", f"{info.get('RAM_Total_GB', 0)} GB", f"{info.get('RAM_Libre_GB', 0)} GB libres")
        c4.metric("Tiempo Encendida", f"{info.get('UptimeHoras', 0)} hs", f"{info.get('Nucleos', 0)} núcleos")

        st.info(f"**CPU:** {info.get('CPU', 'N/A')}  |  **Host:** `{info.get('Equipo', 'N/A')}`")

        ram_total = info.get("RAM_Total_GB", 1) or 1
        ram_libre = info.get("RAM_Libre_GB", 0)
        ram_usada = round(ram_total - ram_libre, 1)
        pct_ram = min(max(ram_usada / ram_total, 0.0), 1.0)
        st.write(f"**Uso de Memoria RAM:** {ram_usada} GB usados de {ram_total} GB ({round(pct_ram*100)}%)")
        st.progress(pct_ram)

        st.divider()

        col_ssd, col_part = st.columns(2)
        with col_ssd:
            st.subheader("💾 Discos Físicos (SSD / NVMe)")
            discos = info.get("DiscosFisicos", [])
            if discos:
                df_discos = pd.DataFrame(discos)
                df_discos.columns = ["Modelo", "Tipo", "Salud", "Capacidad (GB)"]
                st.dataframe(df_discos, use_container_width=True, hide_index=True)

        with col_part:
            st.subheader("📊 Espacio Usado vs. Libre")
            volumenes = info.get("Volumenes", [])
            if volumenes:
                df_vol = pd.DataFrame(volumenes)
                df_chart = df_vol.set_index("DeviceID")[["UsadoGB", "LibreGB"]]
                df_chart.columns = ["Usado (GB)", "Libre (GB)"]
                st.bar_chart(df_chart, color=["#FF6B6B", "#4ECDC4"])

        st.divider()
        st.subheader("📤 Compartir o Descargar Ficha Técnica")

        resumen_discos_txt = "\n".join([
            f"  - {d.get('FriendlyName')} ({d.get('MediaType')}, {d.get('SizeGB')} GB) - Salud: {d.get('HealthStatus')}"
            for d in info.get("DiscosFisicos", [])
        ])
        resumen_vol_txt = "\n".join([
            f"  - Unidad {v.get('DeviceID')} {v.get('VolumeName') or ''}: {v.get('LibreGB')} GB libres de {v.get('TotalGB')} GB"
            for v in info.get("Volumenes", [])
        ])

        reporte_texto = f"""=== FICHA TECNICA DE EQUIPO ===
Equipo: {info.get('Equipo')}
Sistema: {info.get('Windows')} (Build {info.get('Build')})
CPU: {info.get('CPU')} ({info.get('Nucleos')} nucleos)
RAM: {ram_usada} GB usados / {ram_total} GB totales ({ram_libre} GB libres)
Tiempo activo: {info.get('UptimeHoras')} horas
Unidades Fisicas:
{resumen_discos_txt}
Particiones:
{resumen_vol_txt}
==============================="""

        st.code(reporte_texto, language="text")

        col_dl1, col_dl2 = st.columns(2)
        with col_dl1:
            st.download_button(
                label="📄 Descargar Reporte en TXT",
                data=reporte_texto,
                file_name=f"reporte_{info.get('Equipo', 'pc')}.txt",
                mime="text/plain",
                use_container_width=True
            )
        with col_dl2:
            pdf_bytes = generar_pdf_reporte(reporte_texto)
            st.download_button(
                label="📕 Descargar Reporte en PDF",
                data=pdf_bytes,
                file_name=f"reporte_{info.get('Equipo', 'pc')}.pdf",
                mime="application/pdf",
                use_container_width=True
            )


# ---------------------------------------------------------------------
# PESTAÑA 2: AGENTE 1 - ASISTENTE LOCAL PARA EL USUARIO FINAL
# ---------------------------------------------------------------------
with tab_usuario:
    st.subheader("🩺 Diagnóstico Guiado para el Usuario")
    st.write("Selecciona un problema común o escribe qué te sucede en esta PC:")

    b1, b2, b3 = st.columns(3)
    prompt_rapido = ""
    if b1.button("🌐 Internet lento o sin conexión", use_container_width=True):
        prompt_rapido = "Tengo problemas con internet o está muy lento. Revisa mi conexión y estado de red."
    if b2.button("🐢 La PC anda lenta o pesada", use_container_width=True):
        prompt_rapido = "Siento la computadora lenta. Revisa mi RAM, espacio en disco, tiempo encendida y errores de Windows."
    if b3.button("🖨️ No funciona la impresora", use_container_width=True):
        prompt_rapido = "No puedo imprimir. Revisa el servicio de impresión (Spooler) en Windows."

    consulta_usuario = st.text_input(
        "Describe el síntoma:",
        value=prompt_rapido,
        placeholder="Ej: Se me corta el Wi-Fi o tengo poco espacio en C:"
    )

    if st.button("🔍 Analizar mi PC", type="primary") or prompt_rapido:
        texto_final = prompt_rapido or consulta_usuario
        if not texto_final.strip():
            st.warning("Escribe o selecciona un problema.")
        else:
            with st.spinner("Ejecutando pruebas y analizando telemetría del equipo..."):
                try:
                    instrucciones = (
                        "Eres un asistente amigable de soporte técnico para usuarios de Windows. "
                        "Usa las herramientas disponibles para revisar el equipo antes de responder. "
                        "Habla en lenguaje claro y sin tecnicismos innecesarios. Estructura tu respuesta en:\n"
                        "1. **Qué revisé en tu PC**\n"
                        "2. **Qué encontré**\n"
                        "3. **Pasos simples para solucionarlo**"
                    )
                    resp = client.models.generate_content(
                        model=MODELO_ACTIVO,
                        contents=texto_final,
                        config=types.GenerateContentConfig(
                            system_instruction=instrucciones,
                            tools=[probar_red, revisar_servicio, revisar_estado_general],
                            temperature=0.1,
                        ),
                    )
                    st.success("¡Revisión completada!")
                    st.markdown(resp.text)
                except Exception as e:
                    st.error(f"Error en el asistente: {e}")

    st.divider()
    st.subheader("🧰 Reparaciones Seguras en 1 Clic")
    r1, r2, r3 = st.columns(3)
    with r1:
        if st.button("🔄 Limpiar Caché DNS", use_container_width=True):
            st.toast(reparar_dns(), icon="✅")
    with r2:
        if st.button("🖨️ Reiniciar Cola de Impresión", use_container_width=True):
            st.toast(reiniciar_impresion(), icon="✅")
    with r3:
        if st.button("🧹 Borrar Archivos Temporales", use_container_width=True):
            with st.spinner("Limpiando..."):
                st.toast(limpiar_temporales(), icon="✅")


# ---------------------------------------------------------------------
# PESTAÑA 3: AGENTE 2 - TRIAGE DE TICKETS NIVEL 3 (AD / RED / JSON)
# ---------------------------------------------------------------------
with tab_triage:
    st.subheader("🎫 Agente Clasificador de Tickets (Nivel 3)")
    st.write("Analiza tickets entrantes, consulta Active Directory / hosts corporativos y devuelve el JSON estructurado para ServiceNow o Jira.")

    col_ej1, col_ej2 = st.columns(2)
    ticket_preset = (
        "Usuario: jperez | Equipo: PC-FIN-04. "
        "Mensaje: 'Buen día, volví de vacaciones y no puedo entrar a mi sesión ni a las "
        "carpetas compartidas. Me dice error de autenticación o red.'"
    )
    if col_ej1.button("Cargar ejemplo: Cuenta bloqueada (jperez)", use_container_width=True):
        st.session_state.ticket_input = ticket_preset
    if col_ej2.button("Cargar ejemplo: Servidor caído (SRV-FILES-02)", use_container_width=True):
        st.session_state.ticket_input = (
            "Usuario: mgarcia | Equipo: SRV-FILES-02. "
            "Mensaje: 'Nadie en el piso puede acceder al servidor de archivos compartido desde hace 10 minutos.'"
        )

    ticket_texto = st.text_area(
        "Contenido del Ticket entrante:",
        value=st.session_state.get("ticket_input", ticket_preset),
        height=100
    )

    if st.button("🤖 Procesar Ticket con Agente Nivel 3", type="primary"):
        if not ticket_texto.strip():
            st.warning("Ingresa el texto de un ticket.")
        else:
            st.session_state.logs_triage = []
            with st.spinner("Investigando en Active Directory y red corporativa..."):
                try:
                    sys_triage = (
                        "Eres un Ingeniero de Soporte IT Nivel 3 automatizado. "
                        "Analiza el ticket, ejecuta las herramientas de diagnóstico necesarias "
                        "para encontrar la causa raíz y concluye con un resumen técnico preciso."
                    )
                    resp_diag = client.models.generate_content(
                        model=MODELO_ACTIVO,
                        contents=ticket_texto,
                        config=types.GenerateContentConfig(
                            system_instruction=sys_triage,
                            tools=[check_host_status, check_ad_user_status],
                            temperature=0.1,
                        ),
                    )

                    prompt_json = f"""
                    Basado en este ticket original: '{ticket_texto}'
                    Y en los hallazgos obtenidos: '{resp_diag.text}'
                    Genera el objeto JSON final de clasificación y diagnóstico.
                    """
                    ficha_json = client.models.generate_content(
                        model=MODELO_ACTIVO,
                        contents=prompt_json,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=DiagnosticoTicket,
                            temperature=0.0,
                        ),
                    )

                    datos_ticket = json.loads(ficha_json.text)

                    col_res1, col_res2 = st.columns([1, 1])
                    with col_res1:
                        st.success("Diagnóstico de Ingeniería")
                        if st.session_state.logs_triage:
                            for paso in st.session_state.logs_triage:
                                st.info(f"⚙️ {paso}")
                        st.write(f"**Categoría:** `{datos_ticket['categoria']}`  |  **Prioridad:** `{datos_ticket['prioridad']}`")
                        st.write(f"**Causa Raíz:** {datos_ticket['causa_raiz']}")
                        st.write(f"**Acción Recomendada:** {datos_ticket['accion_recomendada']}")
                        if datos_ticket["requiere_aprobacion_humana"]:
                            st.warning("⚠️ Requiere aprobación de un técnico antes de ejecutar cambios.")

                    with col_res2:
                        st.subheader("Payload JSON (ServiceNow / Jira)")
                        st.json(datos_ticket)

                except Exception as e:
                    st.error(f"Error procesando el ticket: {e}")


# ---------------------------------------------------------------------
# PESTAÑA 4: BENCHMARK DE VELOCIDAD
# ---------------------------------------------------------------------
with tab_bench:
    st.subheader("⚡ Prueba de Rendimiento de CPU y SSD")
    st.write("Mide la capacidad de cálculo de tu procesador y la tasa de transferencia real de tu disco (en el equipo donde corre la app).")

    if st.button("▶️ Iniciar Benchmark", type="primary"):
        with st.spinner("Ejecutando test de CPU y 150 MB en disco..."):
            t0 = time.perf_counter()
            _ = sum(i * i for i in range(20_000_000))
            cpu_seg = round(time.perf_counter() - t0, 3)

            archivo_temp = os.path.join(tempfile.gettempdir(), "bench_portal_it.bin")
            datos = os.urandom(150 * 1024 * 1024)

            tw0 = time.perf_counter()
            with open(archivo_temp, "wb") as f:
                f.write(datos)
                f.flush()
                os.fsync(f.fileno())
            vel_escritura = round(150 / (time.perf_counter() - tw0), 1)

            tr0 = time.perf_counter()
            with open(archivo_temp, "rb") as f:
                _ = f.read()
            vel_lectura = round(150 / (time.perf_counter() - tr0), 1)

            if os.path.exists(archivo_temp):
                os.remove(archivo_temp)

            st.session_state.bench_data = {
                "cpu": cpu_seg,
                "escritura": vel_escritura,
                "lectura": vel_lectura
            }

    if "bench_data" in st.session_state:
        b = st.session_state.bench_data
        m1, m2, m3 = st.columns(3)
        m1.metric("Cálculo CPU (20M ops)", f"{b['cpu']} s", "Menor es más rápido")
        m2.metric("Escritura SSD", f"{b['escritura']} MB/s")
        m3.metric("Lectura SSD", f"{b['lectura']} MB/s")

        df_vel = pd.DataFrame({
            "Operación": ["Escritura Secuencial", "Lectura Secuencial"],
            "Velocidad (MB/s)": [b["escritura"], b["lectura"]]
        }).set_index("Operación")

        st.bar_chart(df_vel, color="#4ECDC4")

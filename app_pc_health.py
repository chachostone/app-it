import os
import re
import time
import json
import tempfile
import subprocess
import pandas as pd
import streamlit as st
from google import genai
from google.genai import types

client = genai.Client()

# =====================================================================
# 1. UTILIDADES POWERSHELL
# =====================================================================

def run_ps(comando: str) -> str:
    """Ejecuta un script de PowerShell y devuelve su salida limpia."""
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", comando],
        capture_output=True,
        text=True,
        timeout=15
    )
    return res.stdout.strip() or res.stderr.strip()


@st.cache_data(ttl=60)
def obtener_inventario_pc() -> dict:
    """Recolecta toda la información de hardware, Windows, RAM y SSDs."""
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


# =====================================================================
# 2. HERRAMIENTAS DEL AGENTE DE DIAGNÓSTICO
# =====================================================================

def probar_red(destino: str = "8.8.8.8") -> str:
    """Prueba conectividad real (ping) y latencia hacia una IP o dominio."""
    if not re.match(r"^[a-zA-Z0-9\.\-]{3,50}$", destino):
        return json.dumps({"error": "Destino inválido."})
    cmd = f"Test-Connection -ComputerName {destino} -Count 2 | Select-Object Address, ResponseTime | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"online": False, "destino": destino})


def revisar_servicio(nombre_servicio: str) -> str:
    """Consulta el estado de un servicio de Windows (ej. Spooler, Dnscache, wuauserv)."""
    if not re.match(r"^[a-zA-Z0-9_\-]{2,40}$", nombre_servicio):
        return json.dumps({"error": "Nombre de servicio inválido."})
    cmd = f"Get-Service -Name '{nombre_servicio}' -ErrorAction SilentlyContinue | Select-Object Name, DisplayName, Status | ConvertTo-Json"
    salida = run_ps(cmd)
    return salida if salida else json.dumps({"existe": False, "servicio": nombre_servicio})


def revisar_estado_general() -> str:
    """Devuelve uso actual de CPU, RAM, discos y últimos 3 errores críticos de Windows."""
    info = obtener_inventario_pc()
    cmd_eventos = """
    Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2} -MaxEvents 3 -ErrorAction SilentlyContinue |
    Select-Object TimeCreated, Id, ProviderName, @{Name='Mensaje';Expression={$_.Message.Substring(0, [Math]::Min(120, $_.Message.Length))}} |
    ConvertTo-Json
    """
    eventos = run_ps(cmd_eventos)
    return json.dumps({"inventario": info, "ultimos_errores": eventos}, ensure_ascii=False)


# =====================================================================
# 3. ACCIONES DE REPARACIÓN SEGURA (EJECUTADAS SOLO POR BOTÓN)
# =====================================================================

def reparar_dns() -> str:
    return run_ps("Clear-DnsClientCache; 'Caché DNS vaciada correctamente.'")

def reiniciar_impresion() -> str:
    return run_ps("Restart-Service -Name Spooler -Force; 'Servicio de cola de impresión reiniciado.'")

def limpiar_temporales() -> str:
    cmd = """
    $antes = (Get-ChildItem $env:TEMP -Recurse -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    Remove-Item "$env:TEMP\\*" -Recurse -Force -ErrorAction SilentlyContinue
    $liberadoMB = [math]::Round($antes / 1MB, 1)
    "Limpieza completada. Se liberaron aprox. $liberadoMB MB de archivos temporales."
    """
    return run_ps(cmd)


# =====================================================================
# 4. INTERFAZ VISUAL AMIGABLE (STREAMLIT)
# =====================================================================

st.set_page_config(page_title="Centro de Salud y Soporte PC", page_icon="💻", layout="wide")

st.title("💻 Centro de Salud y Soporte de tu PC")
st.caption("Diagnóstico inteligente, inventario de hardware y soluciones rápidas en un solo lugar.")

tab_equipo, tab_soporte, tab_bench = st.tabs([
    "🖥️ Mi Equipo y Discos",
    "🩺 Solucionar Problemas (IA)",
    "⚡ Benchmark de Velocidad"
])

# ---------------------------------------------------------------------
# PESTAÑA 1: MI EQUIPO Y GRÁFICOS DE HARDWARE
# ---------------------------------------------------------------------
with tab_equipo:
    col_head1, col_head2 = st.columns([3, 1])
    with col_head1:
        st.subheader("Especificaciones del Sistema")
    with col_head2:
        if st.button("🔄 Actualizar datos", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    info = obtener_inventario_pc()

    if "error" in info:
        st.error(f"No se pudo leer el inventario: {info['error']}")
    else:
        # Tarjetas principales
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Sistema Operativo", info.get("Windows", "Windows").replace("Microsoft ", ""))
        c2.metric("Compilación (Build)", f"{info.get('Build', 'N/A')}", f"v{info.get('Version', '')}")
        c3.metric("Memoria RAM Total", f"{info.get('RAM_Total_GB', 0)} GB", f"{info.get('RAM_Libre_GB', 0)} GB libres")
        c4.metric("Tiempo Encendida", f"{info.get('UptimeHoras', 0)} hs", f"{info.get('Nucleos', 0)} núcleos CPU")

        st.info(f"**Procesador:** {info.get('CPU', 'N/A')}  |  **Nombre del Equipo:** `{info.get('Equipo', 'N/A')}`")

        # Gráfico de RAM
        ram_total = info.get("RAM_Total_GB", 1)
        ram_libre = info.get("RAM_Libre_GB", 0)
        ram_usada = round(ram_total - ram_libre, 1)
        pct_ram = min(max(ram_usada / ram_total, 0.0), 1.0)
        st.write(f"**Uso de Memoria RAM:** {ram_usada} GB en uso de {ram_total} GB ({round(pct_ram*100)}%)")
        st.progress(pct_ram)

        st.divider()

        # Discos Físicos (SSDs / HDDs) y Gráfico de Particiones
        col_ssd, col_part = st.columns([1, 1])

        with col_ssd:
            st.subheader("💾 Unidades Físicas (SSD / NVMe)")
            discos = info.get("DiscosFisicos", [])
            if discos:
                df_discos = pd.DataFrame(discos)
                df_discos.columns = ["Modelo", "Tipo", "Salud", "Capacidad (GB)"]
                st.dataframe(df_discos, use_container_width=True, hide_index=True)
            else:
                st.write("No se detectaron unidades físicas.")

        with col_part:
            st.subheader("📊 Espacio Usado vs. Libre por Unidad")
            volumenes = info.get("Volumenes", [])
            if volumenes:
                df_vol = pd.DataFrame(volumenes)
                df_chart = df_vol.set_index("DeviceID")[["UsadoGB", "LibreGB"]]
                df_chart.columns = ["Usado (GB)", "Libre (GB)"]
                st.bar_chart(df_chart, color=["#FF6B6B", "#4ECDC4"])

        st.divider()

        # Botón para compartir ficha técnica limpia con soporte
        st.subheader("📤 Compartir información con Soporte Técnico")
        st.caption("Copia este resumen para enviarlo por WhatsApp, Teams o correo sin revelar datos personales.")

        resumen_discos_txt = "\n".join([
            f"  - {d.get('FriendlyName')} ({d.get('MediaType')}, {d.get('SizeGB')} GB) - Estado: {d.get('HealthStatus')}"
            for d in info.get("DiscosFisicos", [])
        ])
        resumen_vol_txt = "\n".join([
            f"  - Unidad {v.get('DeviceID')} {v.get('VolumeName') or ''}: {v.get('LibreGB')} GB libres de {v.get('TotalGB')} GB"
            for v in info.get("Volumenes", [])
        ])

        reporte_texto = f"""=== FICHA TÉCNICA DE EQUIPO ===
Equipo: {info.get('Equipo')}
Sistema: {info.get('Windows')} (Build {info.get('Build')})
CPU: {info.get('CPU')} ({info.get('Nucleos')} núcleos)
RAM: {ram_usada} GB usados / {ram_total} GB totales ({ram_libre} GB libres)
Tiempo activo: {info.get('UptimeHoras')} horas
Unidades Físicas:
{resumen_discos_txt}
Particiones:
{resumen_vol_txt}
==============================="""

        st.code(reporte_texto, language="text")


# ---------------------------------------------------------------------
# PESTAÑA 2: ASISTENTE DE SOLUCIÓN DE PROBLEMAS
# ---------------------------------------------------------------------
with tab_soporte:
    st.subheader("¿En qué te puedo ayudar hoy?")
    st.write("Elige un síntoma rápido o describe lo que pasa con tus palabras:")

    # Botones rápidos de 1 clic para usuarios no técnicos
    b1, b2, b3 = st.columns(3)
    prompt_rapido = ""
    if b1.button("🌐 Internet lento o sin conexión", use_container_width=True):
        prompt_rapido = "Tengo problemas con internet o está muy lento. Revisa mi conexión y estado de red."
    if b2.button("🐢 La PC anda lenta o pesada", use_container_width=True):
        prompt_rapido = "Siento la computadora lenta. Revisa mi RAM, espacio en disco, tiempo encendida y errores de Windows."
    if b3.button("🖨️ No funciona la impresora", use_container_width=True):
        prompt_rapido = "No puedo imprimir. Revisa el servicio de impresión (Spooler) en Windows."

    consulta_usuario = st.text_input(
        "O escribe tu problema aquí:",
        value=prompt_rapido,
        placeholder="Ej: Se me desconecta el Wi-Fi o me queda poco espacio en C:"
    )

    if st.button("🔍 Analizar y buscar solución", type="primary") or prompt_rapido:
        texto_final = prompt_rapido or consulta_usuario
        if not texto_final.strip():
            st.warning("Por favor escribe o selecciona un problema.")
        else:
            with st.spinner("Revisando tu computadora..."):
                try:
                    instrucciones = (
                        "Eres un asistente amigable de soporte técnico para usuarios de Windows. "
                        "Usa las herramientas disponibles para revisar el equipo real antes de responder. "
                        "Habla en lenguaje claro y sin tecnicismos innecesarios. Estructura tu respuesta en:\n"
                        "1. **Qué revisé en tu PC**\n"
                        "2. **Qué encontré**\n"
                        "3. **Pasos simples para solucionarlo**"
                    )
                    resp = client.models.generate_content(
                        model="gemini-3.5-flash-lite",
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
                    st.error(f"No se pudo completar el análisis: {e}")

    st.divider()
    st.subheader("🧰 Reparaciones Rápidas (1 Clic)")
    st.caption("Acciones seguras que puedes ejecutar tú mismo sin riesgos:")

    r1, r2, r3 = st.columns(3)
    with r1:
        if st.button("🔄 Limpiar Caché de Internet (DNS)", use_container_width=True):
            st.toast(reparar_dns(), icon="✅")
    with r2:
        if st.button("🖨️ Destrabar Cola de Impresión", use_container_width=True):
            st.toast(reiniciar_impresion(), icon="✅")
    with r3:
        if st.button("🧹 Limpiar Archivos Temporales", use_container_width=True):
            with st.spinner("Limpiando temporales..."):
                st.toast(limpiar_temporales(), icon="✅")


# ---------------------------------------------------------------------
# PESTAÑA 3: BENCHMARK VISUAL
# ---------------------------------------------------------------------
with tab_bench:
    st.subheader("⚡ Prueba de Velocidad de CPU y SSD")
    st.write("Mide en segundos la capacidad de cálculo de tu procesador y la velocidad real de tu disco.")

    if st.button("▶️ Iniciar Prueba de Rendimiento", type="primary"):
        with st.spinner("Ejecutando test de CPU y transferencia de 150 MB en SSD..."):
            # CPU
            t0 = time.perf_counter()
            _ = sum(i * i for i in range(20_000_000))
            cpu_seg = round(time.perf_counter() - t0, 3)

            # Disco 150 MB
            archivo_temp = os.path.join(tempfile.gettempdir(), "bench_pc_health.bin")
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
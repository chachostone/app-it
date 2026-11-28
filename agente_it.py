import os
import re
import json
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# Inicializa el cliente (toma GEMINI_API_KEY de las variables de entorno)
client = genai.Client()

# =====================================================================
# 1. DEFINICIÓN DE HERRAMIENTAS (TOOLS DE DIAGNÓSTICO - SOLO LECTURA)
# =====================================================================

def check_host_status(hostname: str) -> str:
    """
    Verifica conectividad (ping), latencia y uptime de un equipo en la red.
    Args:
        hostname: El nombre del equipo corporativo (ej. PC-FIN-04, SRV-APP-01).
    """
    # GUARDRAIL: Validación estricta para evitar inyección de comandos
    if not re.match(r"^[A-Z0-9\-]{3,20}$", hostname.upper()):
        return json.dumps({"error": "Formato de hostname inválido. Acceso bloqueado."})

    print(f"  [TOOL EJECUTADA] -> Corriendo diagnóstico de red en {hostname}...")

    # Simulación de datos (aquí llamarías a subprocess con PowerShell Test-Connection)
    db_simulada = {
        "PC-FIN-04": {"online": True, "latencia_ms": 4, "uptime_dias": 12},
        "SRV-FILES-02": {"online": False, "latencia_ms": None, "error": "Request timed out"}
    }
    resultado = db_simulada.get(hostname.upper(), {"online": True, "latencia_ms": 15, "uptime_dias": 2})
    return json.dumps(resultado)


def check_ad_user_status(username: str) -> str:
    """
    Consulta en Active Directory si un usuario tiene la cuenta bloqueada o contraseña vencida.
    Args:
        username: El nombre de usuario de dominio (ej. jperez, mgarcia).
    """
    if not re.match(r"^[a-zA-Z0-9\._]{2,20}$", username):
        return json.dumps({"error": "Formato de usuario inválido."})

    print(f"  [TOOL EJECUTADA] -> Consultando Active Directory para '{username}'...")

    # Simulación de datos (aquí llamarías a Get-ADUser en PowerShell)
    usuarios_ad = {
        "jperez": {"existe": True, "bloqueada": True, "motivo": "5 intentos fallidos de login", "password_expirada": False},
        "mgarcia": {"existe": True, "bloqueada": False, "password_expirada": True}
    }
    resultado = usuarios_ad.get(username.lower(), {"existe": True, "bloqueada": False, "password_expirada": False})
    return json.dumps(resultado)


# Lista de herramientas disponibles para el modelo
herramientas_disponibles = [check_host_status, check_ad_user_status]


# =====================================================================
# 2. ESTRUCTURA DEL INFORME FINAL (STRUCTURED OUTPUT)
# =====================================================================

class DiagnosticoTicket(BaseModel):
    categoria: str = Field(description="Red, Accesos/AD, Hardware o Software")
    prioridad: str = Field(description="P1 (Crítico), P2 (Alto), P3 (Medio) o P4 (Bajo)")
    causa_raiz: str = Field(description="Resumen técnico de lo que encontraron las herramientas")
    accion_recomendada: str = Field(description="Paso siguiente para el técnico (requiere aprobación)")
    requiere_aprobacion_humana: bool = Field(description="True si hay que modificar algo en sistemas")


# =====================================================================
# 3. EL MOTOR DEL AGENTE (ORQUESTADOR)
# =====================================================================

def procesar_ticket(ticket_texto: str):
    print(f"\n{'='*60}")
    print(f"NUEVO TICKET RECIBIDO:\n{ticket_texto}")
    print(f"{'='*60}\n")

    instrucciones_sistema = """
    Eres un Ingeniero de Soporte IT Nivel 3 automatizado.
    Tu trabajo es analizar el ticket, ejecutar las herramientas de diagnóstico necesarias
    para encontrar la causa raíz, y devolver un diagnóstico estructurado.
    No inventes datos; usa siempre las herramientas disponibles antes de concluir.
    """

    # Paso A: El SDK de Gemini maneja automáticamente el bucle de llamadas a herramientas
    # cuando se le pasan las funciones en `tools` (Automatic Function Calling).
    print("[1/2] Analizando ticket y ejecutando herramientas de diagnóstico...")
    respuesta_diagnostico = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=ticket_texto,
        config=types.GenerateContentConfig(
            system_instruction=instrucciones_sistema,
            tools=herramientas_disponibles,
            temperature=0.1,  # Baja temperatura para decisiones técnicas precisas
        ),
    )

    # Paso B: Con toda la evidencia recolectada en el paso anterior,
    # forzamos una salida JSON limpia para actualizar ServiceNow / Jira.
    print("[2/2] Generando ficha técnica estructurada...")
    prompt_estructurado = f"""
    Basado en este ticket original:
    '{ticket_texto}'

    Y en los hallazgos técnicos obtenidos:
    '{respuesta_diagnostico.text}'

    Genera el objeto JSON final de clasificación y diagnóstico.
    """

    ficha_final = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt_estructurado,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=DiagnosticoTicket,
            temperature=0.0,
        ),
    )

    print("\n--- RESULTADO LISTO PARA EL SISTEMA DE TICKETS ---")
    datos = json.loads(ficha_final.text)
    print(json.dumps(datos, indent=2, ensure_ascii=False))


# =====================================================================
# 4. PRUEBA EN VIVO
# =====================================================================
if __name__ == "__main__":
    ticket_ejemplo = (
        "Usuario: jperez | Equipo: PC-FIN-04. "
        "Mensaje: 'Buen día, volví de vacaciones y no puedo entrar a mi sesión ni a las "
        "carpetas compartidas. Me dice error de autenticación o red.'"
    )
    procesar_ticket(ticket_ejemplo)

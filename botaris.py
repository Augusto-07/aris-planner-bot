from telegram.ext import Application, CommandHandler, MessageHandler, filters
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from datetime import datetime, timedelta
import openai
import os
import pickle
import re
import locale
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv()

# ============================================================================
# CONFIGURACIÓN
# ============================================================================
class BotConfig:
    # ✅ USAR VARIABLES DE ENTORNO
    TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
    OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
    
    GOOGLE_SCOPES = ['https://www.googleapis.com/auth/calendar']
    DEFAULT_TIMEZONE = 'America/Bogota'
    DEFAULT_EVENT_DURATION_HOURS = 1
    OPENAI_MODEL = "gpt-3.5-turbo"

# ============================================================================
# OPENAI - INTEGRACIÓN
# ============================================================================
def init_openai():
    """Inicializa OpenAI"""
    try:
        if not BotConfig.OPENAI_API_KEY:
            print("WARNING: OPENAI_API_KEY no encontrada en variables de entorno")
            return False
            
        openai.api_key = BotConfig.OPENAI_API_KEY
        
        # Probar conexión
        test_response = openai.ChatCompletion.create(
            model=BotConfig.OPENAI_MODEL,
            messages=[{"role": "user", "content": "test"}],
            max_tokens=5
        )
        
        print("✅ OpenAI inicializado correctamente")
        return True
        
    except Exception as e:
        print(f"❌ Error inicializando OpenAI: {e}")
        return False

def classify_intent_with_openai(text: str) -> str:
    """Clasifica intención usando OpenAI"""
    try:
        prompt = f"""Analiza este mensaje de usuario y clasifica la intención en UNA de estas categorías:
        
- "change_name": si quiere cambiar su nombre (ej: "me llamo Juan", "mi nombre es María")
- "create_event": si quiere crear un evento/cita/reunión (ej: "reunión mañana", "cita 15:30")
- "greeting": si es un saludo (ej: "hola", "buenos días")  
- "conversation": para cualquier otra cosa

Mensaje: "{text}"

Responde SOLO con la categoría (ej: create_event):"""

        response = openai.ChatCompletion.create(
            model=BotConfig.OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=20,
            temperature=0.3
        )
        
        result = response.choices[0].message.content.strip().lower()
        
        # Validar respuesta
        valid_intents = ['change_name', 'create_event', 'greeting', 'conversation']
        if result in valid_intents:
            return result
        else:
            return 'conversation'
            
    except Exception as e:
        print(f"Error en OpenAI: {e}")
        # Fallback a clasificación simple
        return classify_intent_simple(text)

# ============================================================================
# CLASIFICACIÓN SIMPLE (FALLBACK)
# ============================================================================
USER_NAMES = {}  # Memoria para nombres personalizados

def classify_intent_simple(text: str) -> str:
    """Clasifica intención del usuario (método simple como fallback)"""
    text = text.lower().strip()
    
    # Detectar cambio de nombre
    if any(phrase in text for phrase in ['me llamo', 'mi nombre es', 'llamame']):
        return 'change_name'
    
    # Detectar eventos por palabras clave
    event_keywords = ['reunion', 'cita', 'evento', 'llamada', 'meeting', 'mañana', 'hoy']
    if any(keyword in text for keyword in event_keywords) or re.search(r'\d{1,2}:\d{2}', text):
        return 'create_event'
    
    # Saludos
    if any(word in text for word in ['hola', 'buenas', 'hi']):
        return 'greeting'
    
    return 'conversation'

def classify_intent(text: str) -> str:
    """Función principal de clasificación"""
    if BotConfig.OPENAI_API_KEY:
        return classify_intent_with_openai(text)
    else:
        return classify_intent_simple(text)

# ============================================================================
# GOOGLE CALENDAR
# ============================================================================
class GoogleCalendar:
    def __init__(self):
        self.service = self._get_service()
    
    def _get_service(self):
        creds = None
        
        if os.path.exists("token.pkl"):
            with open("token.pkl", "rb") as token:
                creds = pickle.load(token)
        
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists("credentials.json"):
                    raise FileNotFoundError("credentials.json not found")
                flow = InstalledAppFlow.from_client_secrets_file(
                    "credentials.json", BotConfig.GOOGLE_SCOPES
                )
                creds = flow.run_local_server(port=0)
            
            with open("token.pkl", "wb") as token:
                pickle.dump(creds, token)
        
        return build("calendar", "v3", credentials=creds)
    
    def create_event(self, title: str, start_time: datetime, end_time: datetime):
        """Crea evento en Google Calendar"""
        event = {
            'summary': title,
            'start': {
                'dateTime': start_time.isoformat(),
                'timeZone': BotConfig.DEFAULT_TIMEZONE,
            },
            'end': {
                'dateTime': end_time.isoformat(),
                'timeZone': BotConfig.DEFAULT_TIMEZONE,
            },
        }
        
        result = self.service.events().insert(calendarId='primary', body=event).execute()
        return result.get('htmlLink', '')

# ============================================================================
# PARSEO DE EVENTOS CON OPENAI
# ============================================================================
def parse_event_with_openai(text: str):
    """Extrae información del evento usando OpenAI"""
    try:
        prompt = f"""Extrae información de este mensaje para crear un evento de calendario:

"{text}"

Extrae:
1. Título del evento
2. Fecha (formato DD/MM/YYYY o relativo como "hoy"/"mañana")  
3. Hora (formato HH:MM en 24h)

Si no hay fecha específica, usa "hoy".
Si no hay hora específica, usa "09:00".

Responde en formato JSON:
{{"title": "...", "date": "...", "time": "..."}}"""

        response = openai.ChatCompletion.create(
            model=BotConfig.OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=100,
            temperature=0.3
        )
        
        import json
        result = json.loads(response.choices[0].message.content.strip())
        
        # Procesar la respuesta de OpenAI
        title = result.get('title', 'Evento programado')
        date_str = result.get('date', 'hoy')
        time_str = result.get('time', '09:00')
        
        # Convertir a datetime
        now = datetime.now()
        hour, minute = map(int, time_str.split(':'))
        
        if date_str.lower() == 'hoy':
            start_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        elif date_str.lower() == 'mañana':
            start_time = (now + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        else:
            # Intentar parsear fecha DD/MM/YYYY
            try:
                day, month, year = map(int, date_str.split('/'))
                start_time = now.replace(year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
            except:
                start_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        
        end_time = start_time + timedelta(hours=BotConfig.DEFAULT_EVENT_DURATION_HOURS)
        
        return title, start_time, end_time
        
    except Exception as e:
        print(f"Error en OpenAI parsing: {e}")
        return parse_event_simple(text)

def parse_event_simple(text: str):
    """Extrae información del evento del texto (método simple como fallback)"""
    now = datetime.now()
    
    # Extraer hora
    time_pattern = r'(\d{1,2}):(\d{2})'
    time_match = re.search(time_pattern, text)
    
    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2))
        start_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    else:
        start_time = now.replace(hour=9, minute=0, second=0, microsecond=0)
    
    # Extraer fecha
    if 'mañana' in text.lower():
        start_time = start_time + timedelta(days=1)
    elif 'hoy' in text.lower() or not any(word in text.lower() for word in ['mañana', 'hoy']):
        pass  # Ya está en hoy
    
    # Fecha específica DD/MM/YYYY
    date_pattern = r'(\d{1,2})/(\d{1,2})/(\d{2,4})'
    date_match = re.search(date_pattern, text)
    if date_match:
        day, month, year = int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3))
        if year < 100:
            year += 2000
        start_time = start_time.replace(year=year, month=month, day=day)
    
    end_time = start_time + timedelta(hours=BotConfig.DEFAULT_EVENT_DURATION_HOURS)
    
    # Extraer título
    title = text
    for pattern in [r'\d{1,2}/\d{1,2}/\d{2,4}', r'\d{1,2}:\d{2}', r'\b(hoy|mañana)\b']:
        title = re.sub(pattern, '', title, flags=re.IGNORECASE)
    
    title = ' '.join(title.split()).strip()
    if len(title) < 3:
        title = "Evento programado"
    
    return title, start_time, end_time

def parse_event(text: str):
    """Función principal de parseo"""
    if BotConfig.OPENAI_API_KEY:
        return parse_event_with_openai(text)
    else:
        return parse_event_simple(text)

# ============================================================================
# BOT CONTROLLER
# ============================================================================
class ArisPlannerBot:
    def __init__(self):
        self.calendar = GoogleCalendar()
        self.openai_available = init_openai()
    
    def get_user_name(self, user_id: int, default_name: str) -> str:
        """Obtiene nombre personalizado o default"""
        return USER_NAMES.get(user_id, default_name)
    
    def set_user_name(self, user_id: int, name: str):
        """Guarda nombre personalizado"""
        USER_NAMES[user_id] = name
    
    async def handle_start(self, update, context):
        user_name = self.get_user_name(update.effective_user.id, update.effective_user.first_name)
        ai_status = "🤖 con IA" if self.openai_available else "📝 modo básico"
        
        message = f"""Hola {user_name}! Soy ArisPlannerBot {ai_status}.

Puedo crear eventos en tu calendario:

**Ejemplos:**
• "Reunión 25/12/2024 15:30"
• "Cita mañana 10:00"  
• "Llamada hoy 16:00"

**Para cambiar tu nombre:**
• "Mi nombre es Juan"
• "Llámame María"

Solo escríbeme y crearé el evento automáticamente."""
        
        await update.message.reply_text(message)
    
    async def handle_message(self, update, context):
        text = update.message.text.strip()
        user_id = update.effective_user.id
        user_name = self.get_user_name(user_id, update.effective_user.first_name)
        
        intent = classify_intent(text)
        
        if intent == 'change_name':
            # Extraer nuevo nombre
            text_lower = text.lower()
            new_name = None
            
            if 'me llamo' in text_lower:
                new_name = text.split('llamo')[1].strip()
            elif 'mi nombre es' in text_lower:
                new_name = text.split('es')[1].strip()
            elif 'llamame' in text_lower:
                new_name = text.split('llamame')[1].strip()
            
            if new_name:
                self.set_user_name(user_id, new_name)
                await update.message.reply_text(f"Perfecto! Ahora te llamaré {new_name}. ¿Necesitas crear algún evento?")
            else:
                await update.message.reply_text("No pude entender el nombre. Intenta: 'Mi nombre es Juan'")
            return
        
        elif intent == 'create_event':
            try:
                # Procesar evento
                msg = await update.message.reply_text("Creando evento...")
                
                title, start_time, end_time = parse_event(text)
                event_url = self.calendar.create_event(title, start_time, end_time)
                
                success_msg = f"""✅ **Evento creado exitosamente**

**Título:** {title}
**Fecha:** {start_time.strftime('%d/%m/%Y')}
**Hora:** {start_time.strftime('%H:%M')} - {end_time.strftime('%H:%M')}

[Ver en Google Calendar]({event_url})"""
                
                await msg.edit_text(success_msg, parse_mode='Markdown')
                
            except Exception as e:
                await update.message.reply_text(f"Error al crear evento: {str(e)}")
            return
        
        elif intent == 'greeting':
            await update.message.reply_text(f"Hola {user_name}! ¿Qué evento quieres crear hoy? \n"
            "Tus datos y eventos están seguros. Solo se usan para agendar en tu propio Google Calendar, "
            "nunca se comparten ni se almacenan fuera de tu cuenta.\n\n"
            "✅ Cumplimos principios de ética en IA y respeto por la privacidad.")
            return
        
        else:
            # Conversación general
            responses = [
                f"Hola {user_name}, no estoy seguro de entender. ¿Quieres crear un evento?",
                f"Puedes decirme algo como 'Reunión mañana 15:00' para crear eventos.",
                f"¿Necesitas ayuda {user_name}? Usa /start para ver ejemplos."
            ]
            import random
            await update.message.reply_text(random.choice(responses))
    
    async def handle_help(self, update, context):
        user_name = self.get_user_name(update.effective_user.id, update.effective_user.first_name)
        ai_status = "🤖 IA activada" if self.openai_available else "📝 Modo básico"
        
        help_text = f"""**Guía de ArisPlannerBot**

Hola {user_name}, aquí tienes ejemplos:
**Estado:** {ai_status}

**Crear eventos:**
• Reunión 28/12/2024 10:00
• Cita médica mañana 15:30  
• Llamada hoy 14:00

**Cambiar nombre:**
• Mi nombre es Juan
• Llámame María

**Comandos:**
• /start - Iniciar
• /help - Esta ayuda

¡Solo escríbeme naturalmente!"""
        
        await update.message.reply_text(help_text, parse_mode='Markdown')

def main():
    print("Iniciando ArisPlannerBot...")
    
    # ✅ Verificar variables de entorno
    if not BotConfig.TOKEN:
        print("ERROR: TELEGRAM_BOT_TOKEN no encontrado en variables de entorno")
        return
    
    # Verificar credenciales
    if not os.path.exists("credentials.json"):
        print("ERROR: credentials.json not found")
        return
    
    # Crear bot
    bot = ArisPlannerBot()
    app = Application.builder().token(BotConfig.TOKEN).build()
    
    # Registrar handlers
    app.add_handler(CommandHandler("start", bot.handle_start))
    app.add_handler(CommandHandler("help", bot.handle_help))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot.handle_message))
    
    print("Bot funcionando correctamente")
    print("Presiona Ctrl+C para detener")
    
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
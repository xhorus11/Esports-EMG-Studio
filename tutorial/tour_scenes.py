"""Guion del video tutorial: narracion (español latino) + acciones automaticas en la aplicacion.

Cada accion es (fraccion_de_la_escena, nombre_accion, argumento). La fraccion (0..1) se
convierte en segundos reales segun la duracion del audio de esa escena.
Las letras sueltas (E M G, A P M...) se escriben separadas para que la voz las deletree bien.
"""
VOICE = "es-MX-DaliaNeural"   # voz neuronal en español de Mexico (natural, acento latino)
RATE = "-3%"

SCENES = [
    {
        "id": "intro",
        "caption": "Bienvenida · Esports EMG Studio v2.0",
        "text": (
            "Hola, y bienvenidos a Esports E M G Studio, la plataforma que desarrollamos en el "
            "Laboratorio Traslacional de Señales e Imágenes Biomédicas, en colaboración con Riot Games. "
            "Su objetivo es registrar, de forma sincronizada, la actividad muscular de ambos antebrazos "
            "de un jugador competitivo, junto con sus clics, sus teclas, el video de la partida y las "
            "acciones por minuto, para estudiar la fatiga muscular durante entrenamientos y torneos. "
            "En este video vamos a recorrer cada módulo, a explicar qué hace y qué ajustes puedes cambiar, "
            "usando la aplicación real en modo demostración, es decir, sin necesidad de conectar los Arduino."
        ),
        "actions": [[0.0, "tab", 0]],
    },
    {
        "id": "interfaz",
        "caption": "Pantalla principal · cronómetro, indicadores, acciones y gráficas",
        "text": (
            "Empecemos por la pantalla principal. Arriba a la izquierda está el nombre de la aplicación, "
            "y a la derecha el cronómetro de grabación, junto con cuatro indicadores de estado: la "
            "sincronización, el protocolo, si el jugador está vivo o muerto, y el estado del video. "
            "Justo debajo está la barra de acciones de la partida, con los botones de grabar, inicio y fin "
            "de protocolo, jugador muerto, marcas personalizadas, y guardar y finalizar. Cada botón muestra, "
            "entre corchetes, la tecla global asociada. A la izquierda tienes cuatro pestañas de configuración, "
            "a la derecha las gráficas en tiempo real, y abajo una barra de estado con la frecuencia mediana "
            "de cada antebrazo."
        ),
        "actions": [],
    },
    {
        "id": "hardware",
        "caption": "Pestaña 1 · Hardware y Sync: dispositivos, protocolo, canales, frecuencia y notch",
        "text": (
            "La primera pestaña es Hardware y Sync. Aquí configuras los dispositivos. Con el Modo Dual "
            "activado, el Arduino derecho registra el antebrazo del mouse, y el izquierdo, el del teclado. "
            "El protocolo, por defecto en automático, detecta si la placa tiene el firmware nuevo versión dos, "
            "el firmware anterior de emg live, o el de Chords. También existe el modo demo, que usaremos hoy. "
            "Elige el puerto C O M de cada placa con el botón Buscar C O M. Puedes escoger, de forma "
            "independiente, uno o dos canales por cada Arduino: el canal uno va en A cero, y el canal dos, "
            "en A dos. La frecuencia de muestreo puede ser de mil, dos mil o cuatro mil hercios; recomendamos "
            "dos mil, y con cuatro mil se usa un solo canal por placa. El filtro notch elimina la interferencia "
            "eléctrica de cincuenta o sesenta hercios, según tu país. Ahora vamos a configurar el brazo "
            "derecho con dos canales."
        ),
        "actions": [[0.0, "tab", 0], [0.88, "set_channels", [2, 1]]],
    },
    {
        "id": "conectar",
        "caption": "Conectar · gráficas en vivo, ventana de tiempo, Auto-Escala Y y Panel Eventos",
        "text": (
            "Al pulsar Conectar, la aplicación abre ambos puertos, detecta el firmware, y durante un segundo "
            "calibra el desfase de reloj entre cada Arduino y el computador. Enseguida aparecen las gráficas "
            "en vivo: un panel por cada canal activo, con la señal filtrada de E M G y la envolvente R M S "
            "de cien milisegundos, y debajo, el panel de eventos con los clics y las teclas. El eje horizontal "
            "está en segundos, y es tiempo real, como un cronómetro, no un simple conteo de muestras. El eje "
            "vertical está en cuentas del conversor análogo digital. Arriba de las gráficas puedes cambiar la "
            "ventana de tiempo visible, entre cuatro y treinta segundos. Con Auto Escala Y ajustas la amplitud "
            "en un solo clic. Y con la casilla Panel Eventos puedes ocultar o mostrar el panel inferior "
            "para ganar espacio."
        ),
        "actions": [
            [0.03, "connect", None],
            [0.55, "window", 15],
            [0.66, "window", 8],
            [0.76, "autoscale", None],
            [0.88, "events_panel", False],
            [0.96, "events_panel", True],
        ],
    },
    {
        "id": "validar",
        "caption": "Validar sincronización (obligatoria) · Calibrar MVC",
        "text": (
            "Antes de grabar hay que validar la sincronización. Al pulsar Validar Sincronización, el sistema "
            "analiza tres segundos de datos de ambos dispositivos. Revisa que la frecuencia real coincida con "
            "la nominal, que no se pierdan muestras, que no haya errores en las tramas, que la señal no esté "
            "saturada, el jitter del puerto U S B, la deriva entre los relojes, y el desfase entre las dos placas. "
            "Cada dispositivo recibe un resultado: aprobado, advertencia o rechazado. Si es rechazado, el botón "
            "Grabar permanece bloqueado, para evitar mediciones inválidas. Opcionalmente puedes activar la prueba "
            "de contracción bilateral simultánea, que mide el desfase por correlación cruzada, y el botón "
            "Calibrar M V C, de cinco segundos, que registra la contracción voluntaria máxima de cada antebrazo "
            "para expresar después la carga en porcentaje de M V C. Todo el reporte queda guardado en el "
            "archivo sync validation punto json. Una aclaración: en esta demostración puede aparecer una "
            "advertencia por jitter, porque el computador está grabando la pantalla al mismo tiempo. En el "
            "laboratorio, con los Arduino conectados directamente a puertos U S B del equipo, y sin hubs, lo "
            "normal es obtener aprobado."
        ),
        "actions": [[0.0, "tab", 0], [0.08, "validate", None], [0.70, "mvc", None]],
    },
    {
        "id": "sesion",
        "caption": "Pestaña 2 · Sesión y Carpetas: organización por videojuego, iniciales y fecha",
        "text": (
            "En la pestaña Sesión y Carpetas defines dónde y cómo se guardan las grabaciones. Elige la carpeta "
            "base, y una de tres estructuras: por videojuego y luego sujeto, por sujeto y luego videojuego, o "
            "todo en un solo nivel por videojuego. Completa el videojuego, que puede ser League of Legends, "
            "Valorant, Teamfight Tactics u otro, las iniciales del sujeto, la fecha y una etiqueta para la "
            "partida. Abajo verás la ruta exacta donde se guardará. Más abajo está la sincronización multimodal: "
            "puedes registrar los clics del mouse y las teclas del teclado, con un modo de privacidad que guarda "
            "solo las teclas de juego, y grabar la pantalla en formato M P 4 resistente a cortes. Ajusta los "
            "cuadros por segundo, la resolución, y qué dedo corresponde a cada botón del mouse. Recuerda guardar "
            "la configuración al terminar."
        ),
        "actions": [
            [0.0, "tab", 1],
            [0.28, "set", ["game_var", "Valorant"]],
            [0.40, "set", ["initials_var", "AB"]],
            [0.50, "set", ["label_var", "Partida_1"]],
        ],
    },
    {
        "id": "bindeos",
        "caption": "Pestaña 3 · Bindeos globales (F6, F7, F8, F9, F10, F12) y asistencia en partida",
        "text": (
            "La pestaña Bindeos y Vista contiene los atajos globales, que funcionan incluso dentro del juego, "
            "sin salir con Alt Tab. Por defecto, F ocho inicia o detiene la grabación. F seis marca el inicio "
            "del protocolo, y F siete el final. F nueve alterna el estado de jugador muerto: la primera vez abre "
            "el periodo, y la segunda lo cierra. F diez inserta una marca personalizada, y F doce guarda y "
            "finaliza de forma segura. Para cambiar cualquier atajo, pulsa Rebindear y presiona la nueva tecla o "
            "combinación. También puedes activar confirmaciones sonoras discretas, y un mini H U D flotante, "
            "siempre visible sobre el juego, que muestra la grabación, el protocolo, el estado de vida y las "
            "acciones por minuto. Por último, puedes fijar manualmente el rango del eje vertical."
        ),
        "actions": [[0.0, "tab", 2]],
    },
    {
        "id": "grabacion",
        "caption": "Partida de ejemplo · F8 grabar · F6 protocolo · F9 muerto · F10 marca · F7 fin · F12 guardar",
        "text": (
            "Veamos una partida de ejemplo. Pulsamos F ocho para iniciar la grabación, y el cronómetro arranca "
            "desde cero. Marcamos el inicio del protocolo con F seis, y aparece una línea verde en todas las "
            "gráficas. Mientras se juega, el sistema registra cada clic y cada tecla, y calcula en vivo las "
            "A P M, las acciones por minuto, y las E A P M, que descartan acciones repetitivas sin valor, "
            "como el spam de clics. Ahora el jugador muere: pulsamos F nueve, y los paneles se sombrean en rojo. "
            "Cuando revive, volvemos a pulsar F nueve, y el periodo muerto queda guardado con su duración exacta. "
            "Agregamos una marca de equipo con F diez. Al terminar, F siete marca el fin del protocolo, y F doce "
            "guarda todo de forma segura, cerrando los archivos y verificando su integridad."
        ),
        "actions": [
            [0.02, "record", None],
            [0.05, "synth", "@0.88"],
            [0.18, "proto_start", None],
            [0.46, "dead", None],
            [0.62, "dead", None],
            [0.70, "marker", None],
            [0.82, "proto_end", None],
            [0.90, "finalize", None],
            [0.95, "tab", 3],
        ],
    },
    {
        "id": "analisis",
        "caption": "Pestaña 4 · Análisis y Visor: resumen, visor sincronizado y reporte de fatiga",
        "text": (
            "En la pestaña Análisis y Visor encuentras las herramientas posteriores a la sesión. Aquí aparece "
            "el resumen de la partida: duración, muestras de cada antebrazo, pérdidas, clics, teclas, A P M "
            "promedio total y activo, E A P M, el pico de A P M en cinco y diez segundos, y los periodos muerto. "
            "El botón Abrir Visor Sincronizado genera una página donde el video y las señales avanzan juntos: al "
            "hacer clic en la gráfica, el video salta a ese instante. El botón Reporte de Fatiga genera una imagen "
            "y una tabla C S V con la frecuencia mediana, la amplitud, el porcentaje de M V C y las A P M, "
            "calculando la pendiente de fatiga sin contar los periodos muerto. Puedes abrir la carpeta de la "
            "sesión, o seleccionar otra sesión guardada para analizarla."
        ),
        "actions": [[0.0, "tab", 3]],
    },
    {
        "id": "vista",
        "caption": "Comodidad · Modo Claro / Modo Oscuro y Vista Amplia",
        "text": (
            "Para mayor comodidad, el botón Modo Oscuro cambia la interfaz al tema oscuro, ideal para ambientes "
            "con poca luz, y la preferencia se guarda automáticamente. Con Ocultar Panel, o Vista Amplia, las "
            "gráficas ocupan toda la pantalla durante la medición, y puedes volver a mostrar el panel cuando "
            "quieras."
        ),
        "actions": [
            [0.15, "theme", "dark"],
            [0.50, "theme", "light"],
            [0.62, "sidebar", False],
            [0.88, "sidebar", True],
        ],
    },
    {
        "id": "cierre",
        "caption": "Flujo recomendado · Conectar → Validar → Configurar → Grabar → Finalizar → Analizar",
        "text": (
            "Con esto cubrimos todos los módulos. Recuerda el flujo recomendado: conectar, validar la "
            "sincronización, configurar la carpeta, grabar con los atajos, finalizar de forma segura y analizar. "
            "Cada sesión guarda la E M G de ambos antebrazos, los clics, las teclas, las marcas, los intervalos, "
            "el video, las A P M y la verificación de integridad. Gracias por ver este tutorial, y mucho éxito "
            "en el estudio."
        ),
        "actions": [[0.0, "tab", 0]],
    },
]

"""
Datos de la demostración del video (HU-44): usuarios, edición y artículos.

Los usa el comando "sembrar_demo". Son datos de ejemplo, inventados para la
demo; los correos se arman con el Gmail del equipo y un alias "+", así todos
los mensajes llegan a una sola bandeja.
"""

CLAVE_DEMO = "NexoDemo#2026"

# Usuarios: clave del alias, nombres, apellidos, afiliación, roles, especialidades.
USUARIOS = [
    ("laura", "Laura", "Gómez Ríos", "Universidad del Valle",
     ["COMITE", "AUTOR"], ["Sistemas Inteligentes", "Educación en Informática"]),
    ("andres", "Andrés", "Mejía Torres", "Universidad Icesi",
     ["COMITE"], ["Tecnologías en Informática", "Software en la práctica"]),
    ("carolina", "Carolina", "Restrepo Díaz", "Pontificia Universidad Javeriana Cali",
     ["COMITE"], ["Educación en Informática", "Sistemas de Software"]),
    ("felipe", "Felipe", "Ocampo Vargas", "Universidad Autónoma de Occidente",
     ["COMITE"], ["Sistemas de Software", "Sistemas Inteligentes"]),
    ("maria", "María Fernanda", "Castillo", "Universidad del Valle", ["AUTOR"], []),
    ("daniel", "Daniel", "Herrera Ospina", "Universidad del Cauca", ["AUTOR"], []),
    ("valentina", "Valentina", "Muñoz Arango", "Universidad Autónoma de Occidente", ["AUTOR"], []),
    ("sebastian", "Sebastián", "Rojas Pineda", "Universidad Santiago de Cali", ["AUTOR"], []),
]

RUBRICA = [
    {"nombre": "Originalidad", "descripcion": "Aporte novedoso frente al estado del arte.", "puntaje_maximo": 25},
    {"nombre": "Rigor metodológico", "descripcion": "Diseño, datos y análisis adecuados.", "puntaje_maximo": 25},
    {"nombre": "Claridad", "descripcion": "Redacción, estructura y figuras.", "puntaje_maximo": 25},
    {"nombre": "Relevancia", "descripcion": "Pertinencia para la línea temática y el evento.", "puntaje_maximo": 25},
]

SALAS = [
    {"nombre": "Auditorio Principal", "capacidad": 120, "enlace_virtual": ""},
    {"nombre": "Sala 201 - Edificio de Ingeniería", "capacidad": 40, "enlace_virtual": ""},
    {"nombre": "Sala Virtual", "capacidad": 100, "enlace_virtual": "https://meet.google.com/nexo-demo-2027"},
]

# Estado al que llega cada artículo:
#   PUBLICACION  -> con aval para publicación (corrección, final y avales).
#   PRESENTACION -> con aval para presentación (corrección y avales).
#   APROBADO     -> aprobado; la corrección se sube en el video.
#   DOS_DE_TRES  -> en revisión con 2 de 3 evaluaciones; la 3.ª, en el video.
#   RECHAZADO    -> 2 jurados rechazan.
#   SIN_EVALUAR  -> en revisión sin evaluaciones; se deshabilita en el video.
# A9 no se carga: se postula en vivo.
ARTICULOS = [
    {"codigo": "A1", "autor": "maria", "destino": "PUBLICACION", "linea": "Sistemas Inteligentes",
     "titulo": "Detección temprana de fracturas óseas en radiografías con redes neuronales convolucionales",
     "palabras": "redes neuronales, visión por computador, salud, fracturas",
     "coautores": [("Paula Castro", "paula.castro@correounivalle.edu.co", "Universidad del Valle")],
     "resumen": "Las fracturas óseas no detectadas a tiempo generan complicaciones y costos en los servicios de urgencias. Este trabajo propone un modelo de redes neuronales convolucionales entrenado con radiografías anotadas para apoyar al médico en la detección temprana de fracturas. El modelo alcanzó una exactitud del 91 % en el conjunto de prueba y redujo el tiempo de revisión de cada imagen. Se discuten las limitaciones del conjunto de datos y la necesidad de validación clínica antes de su uso en hospitales."},
    {"codigo": "A2", "autor": "daniel", "destino": "PUBLICACION", "linea": "Sistemas de Software",
     "titulo": "Arquitectura de microservicios para la gestión de historias clínicas en hospitales regionales",
     "palabras": "microservicios, arquitectura de software, salud digital",
     "coautores": [("Juan Pablo Ortiz", "juanpablo.ortiz@unicauca.edu.co", "Universidad del Cauca")],
     "resumen": "Los hospitales regionales suelen operar sistemas monolíticos difíciles de mantener y de integrar. Se presenta una arquitectura de microservicios con contenedores, una pasarela de API y mensajería asíncrona para gestionar historias clínicas. La propuesta se validó con un prototipo que atendió 500 solicitudes por segundo sin pérdida de datos. Los resultados muestran mejoras en disponibilidad y en el tiempo de despliegue de nuevas funciones."},
    {"codigo": "A3", "autor": "valentina", "destino": "PRESENTACION", "linea": "Educación en Informática",
     "titulo": "Gamificación en cursos introductorios de programación: experiencia en primer semestre",
     "palabras": "gamificación, enseñanza de la programación, deserción",
     "coautores": [("Natalia Vargas", "natalia.vargas@uao.edu.co", "Universidad Autónoma de Occidente"),
                   ("Camilo Salazar", "camilo.salazar@uao.edu.co", "Universidad Autónoma de Occidente")],
     "resumen": "La deserción en los primeros cursos de programación es alta. Este trabajo describe la aplicación de estrategias de gamificación, como insignias, retos semanales y tablas de posiciones, en un curso de primer semestre con 120 estudiantes. Se compararon dos grupos durante un semestre: el grupo gamificado mostró mayor participación y una reducción del 18 % en la deserción. Se presentan recomendaciones para docentes que quieran replicar la experiencia."},
    {"codigo": "A4", "autor": "sebastian", "destino": "PRESENTACION", "linea": "Tecnologías en Informática",
     "titulo": "Monitoreo de redes de campus universitario con herramientas de software libre",
     "palabras": "redes, monitoreo, software libre, infraestructura TI",
     "coautores": [],
     "resumen": "Las redes de campus universitario crecen sin una visibilidad clara de su estado. Se implementó una solución de monitoreo con herramientas de software libre que recolecta métricas de dispositivos, genera alertas y presenta tableros en tiempo real. En tres meses de operación se detectaron fallas antes de que afectaran a los usuarios y se redujo el tiempo medio de atención de incidentes en un 35 %. Se documentan la instalación y las lecciones aprendidas."},
    {"codigo": "A5", "autor": "maria", "destino": "APROBADO", "linea": "Software en la práctica",
     "titulo": "Pruebas automatizadas en equipos ágiles: estudio de caso en una empresa de software de Cali",
     "palabras": "pruebas automatizadas, metodologías ágiles, calidad de software",
     "coautores": [("Esteban Molina", "esteban.molina@empresa.com.co", "Empresa de software de Cali")],
     "resumen": "Muchos equipos ágiles postergan la automatización de pruebas por falta de tiempo. Este estudio de caso analiza la adopción de pruebas unitarias, de integración y de extremo a extremo en una empresa de software de Cali durante seis meses. Los defectos que llegaron a producción se redujeron en un 40 % y el tiempo de cada liberación bajó de dos días a cuatro horas. Se proponen prácticas para introducir la automatización de forma gradual."},
    {"codigo": "A6", "autor": "daniel", "destino": "DOS_DE_TRES", "linea": "Sistemas Inteligentes",
     "titulo": "Asistente conversacional para la orientación académica de estudiantes universitarios",
     "palabras": "procesamiento de lenguaje natural, chatbot, orientación académica",
     "coautores": [],
     "resumen": "Los estudiantes consultan con frecuencia las mismas dudas académicas, lo que congestiona las oficinas de atención. Se desarrolló un asistente conversacional que responde preguntas sobre matrícula, calendario y trámites a partir de los reglamentos de la universidad. En una prueba piloto con 300 estudiantes, el asistente resolvió el 78 % de las consultas sin intervención humana. Se analizan los errores más comunes y las mejoras propuestas."},
    {"codigo": "A7", "autor": "valentina", "destino": "RECHAZADO", "linea": "Sistemas de Software",
     "titulo": "Sistema de recomendación de cursos electivos basado en el historial académico",
     "palabras": "sistemas de recomendación, analítica académica",
     "coautores": [],
     "resumen": "Elegir cursos electivos sin orientación lleva a decisiones poco informadas. Se propone un sistema que recomienda electivas según el historial académico y los intereses declarados por el estudiante. El prototipo se probó con datos anonimizados de dos cohortes. Aunque las recomendaciones fueron bien valoradas, el estudio tiene limitaciones en el tamaño de la muestra y en la validación de los resultados."},
    {"codigo": "A8", "autor": "laura", "destino": "SIN_EVALUAR", "linea": "Educación en Informática",
     "titulo": "Laboratorios virtuales para la enseñanza de redes de computadores",
     "palabras": "laboratorios virtuales, redes de computadores, educación",
     "coautores": [],
     "resumen": "La enseñanza de redes requiere equipos costosos que no siempre están disponibles. Se diseñaron laboratorios virtuales con simuladores de red para que los estudiantes practiquen la configuración de enrutadores y conmutadores desde cualquier lugar. La experiencia se aplicó en dos cursos y los estudiantes mejoraron sus resultados en las prácticas evaluadas."},
]

COMENTARIO_ACEPTADO = (
    "Trabajo pertinente y bien estructurado. Se sugiere ampliar la descripción "
    "de la metodología y aclarar las métricas utilizadas."
)
COMENTARIO_RECHAZADO = (
    "La muestra es pequeña y la validación de los resultados no es suficiente "
    "para sustentar las conclusiones."
)
COMENTARIO_AVAL = "La versión atiende las observaciones de los jurados."

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite de validación - Evaluación 3 (Dulce Hogar)
=================================================

Qué hace
--------
1. Ejecuta contra el sistema REAL (gateway :8000 y servicios privados) las pruebas
   automatizables del protocolo (P01..P24, P32, P33) y guarda, por ejecución, evidencias
   crudas y depuradas (sin tokens, sin contraseñas) en  evidencias/RUN_<etiqueta>/.
2. Genera las tablas LaTeX que consume expediente_eval3.tex
   (evidencias/informe/*.tex): fichas de prueba, resultados, comparación entre
   ejecuciones, indicadores, trazabilidad, conclusiones e índice de evidencias.
3. Fusiona los resultados de las pruebas MANUALES (P25..P31, P34, P35; se hacen una sola vez)
   desde evidencias/manuales.csv (una fila por prueba; se crea sola).

Uso (desde la carpeta donde está expediente_eval3.tex, con el venv del Backend activo)
-------------------------------------------------------------------------------------
  export E3_ADMIN_PASS='<clave de la cuenta operador>'     # no se guarda en ninguna evidencia
  export E3_CLIENT_PASS='<clave para las 2 cuentas cliente de prueba>'
  python pruebas_e3.py --run A        # ejecución 1 (estado inicial controlado)
  python pruebas_e3.py --run B        # ejecución 2, independiente
  python pruebas_e3.py --informe      # regenera tablas .tex (p. ej. tras editar manuales.csv)

Reglas de integridad
--------------------
* Una carpeta RUN_<x> nunca se sobrescribe. Si el sistema cambia de versión, use otra etiqueta.
* Al terminar cada ejecución se restaura el stock original de todos los productos
  (PUT /api/products/{id} como operador) y se eliminan los productos temporales.
  Los pedidos, mensajes de contacto y cuentas de prueba permanecen: el sistema no ofrece su eliminación.
* Una prueba que falla se registra como FALLIDA. No se reintenta ni se ajusta el criterio.
"""
from __future__ import annotations

import argparse
import csv
import importlib.metadata as im
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

try:  # se importa aquí para poder regenerar informes sin httpx
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

# --------------------------------------------------------------------------------------
# Configuración (sin secretos en el código)
# --------------------------------------------------------------------------------------
PROTOCOLO_VERSION = "1.1"
PROTOCOLO_FECHA = "2026-12-08"

GATEWAY = os.getenv("E3_GATEWAY", "http://127.0.0.1:8000")
AUTH_DIRECT = os.getenv("E3_AUTH", "http://127.0.0.1:8100")
INVENTORY_DIRECT = os.getenv("E3_INVENTORY", "http://127.0.0.1:9200")
ORDERS_DIRECT = os.getenv("E3_ORDERS", "http://127.0.0.1:9400")
CLIENTS_DIRECT = os.getenv("E3_CLIENTS", "http://127.0.0.1:9300")
PAYMENTS_DIRECT = os.getenv("E3_PAYMENTS", "http://127.0.0.1:9500")
GRAPHQL_DIRECT = os.getenv("E3_GRAPHQL", "http://127.0.0.1:8090")

ADMIN_USER = os.getenv("E3_ADMIN_USER", "admin@dulcehogar.cl")
ADMIN_PASS = os.getenv("E3_ADMIN_PASS")
CLIENT_PASS = os.getenv("E3_CLIENT_PASS")
C1 = os.getenv("E3_CLIENT1", "cliente1.e3@example.cl")
C2 = os.getenv("E3_CLIENT2", "cliente2.e3@example.cl")

CARD_OK = "4242424242424241"      # ficticia: la pasarela simulada acepta
CARD_FAIL = "4242424242420000"    # ficticia: termina en 0000 -> rechazada por la pasarela simulada
EVID = Path(os.getenv("E3_EVID_DIR", "evidencias"))
INFORME = EVID / "informe"
MANUAL_CSV = EVID / "manuales.csv"

ESTADOS = ("aprobada", "fallida", "bloqueada", "no_ejecutada")
ESTADO_TXT = {"aprobada": "Aprobada", "fallida": "Fallida", "bloqueada": "Bloqueada",
              "no_ejecutada": "No ejecutada"}

# --------------------------------------------------------------------------------------
# Metadatos: requisitos, flujos y pruebas (fuente única para el expediente)
# --------------------------------------------------------------------------------------
REQS = {
    "R01": dict(n="Catálogo público con precio y stock",
                afirm="El catálogo se consulta sin sesión y devuelve datos coherentes.",
                lim="8 productos de prueba, una sola máquina, sin carga concurrente.",
                riesgo="Comportamiento bajo carga no medido.",
                acc="Si se declara un objetivo de latencia, medirlo con k6 sobre el flujo real."),
    "R02": dict(n="Autenticación con sesión por token",
                afirm="Solo credenciales válidas producen sesión; credenciales inválidas y operaciones sin token se rechazan.",
                lim="Cuentas ficticias; contraseñas con SHA-256 sin sal (L01).",
                riesgo="Sin límite de intentos de login (L04).",
                acc="Hash adaptativo con sal y limitación de intentos."),
    "R03": dict(n="Cierre y revocación de sesión",
                afirm="Un token cerrado deja de ser válido (401) y un segundo cierre se rechaza.",
                lim="La expiración automática (60 min) no se simuló (L17).",
                riesgo="Comportamiento al expirar sin evidencia directa.",
                acc="Probar con TTL corto en un entorno de prueba."),
    "R04": dict(n="Pedido con reserva de stock",
                afirm="Un pedido válido descuenta stock y queda persistido; un lote sin stock se revierte completo.",
                lim="Pruebas secuenciales con un producto de referencia.",
                riesgo="Concurrencia no probada (L09).",
                acc="Pruebas concurrentes e índices únicos."),
    "R05": dict(n="Precios calculados y validados en el servidor",
                afirm="El servidor no acepta totales ni precios de ítem manipulados por el navegador.",
                lim="Solo se manipularon total y precio de ítem; otros campos no se fuzzearon.",
                riesgo="Otros vectores de manipulación no explorados.",
                acc="Ampliar casos negativos (cantidades, tipos, valores extremos)."),
    "R06": dict(n="Idempotencia ante reintentos de pedido",
                afirm="Repetir la misma idempotency_key no duplica pedido ni descuento de stock.",
                lim="Prueba secuencial; sin índice único la concurrencia no está garantizada (L09).",
                riesgo="Doble envío simultáneo podría crear dos pedidos.",
                acc="Índice único (cliente, idempotency_key) y prueba concurrente."),
    "R07": dict(n="Pago con validación de monto, propiedad y estado",
                afirm="El pago exige monto igual al total, pedido propio y en estado pendiente; el pedido pasa a pagado.",
                lim="Pasarela simulada (doble de prueba, L08): no acredita interoperabilidad con un proveedor real.",
                riesgo="Carreras entre pagos simultáneos no probadas.",
                acc="Transición atómica de estado y proveedor sandbox real."),
    "R08": dict(n="Compensación de stock ante pago rechazado",
                afirm="Un pago rechazado devuelve el stock una sola vez y marca el pedido como rechazado.",
                lim="Rechazo determinado por regla de tarjeta simulada.",
                riesgo="Fallo de Inventory durante la compensación requiere conciliación manual.",
                acc="Cola de reintentos o patrón outbox."),
    "R09": dict(n="Aislamiento por propiedad en pedidos (REST y GraphQL)",
                afirm="Un cliente solo ve y opera sus pedidos; el acceso ajeno se rechaza sin revelar datos.",
                lim="Dos cuentas cliente y una cuenta operador de prueba.",
                riesgo="Otros roles no existen en la versión evaluada.",
                acc="Ampliar la matriz de roles."),
    "R10": dict(n="Administración del catálogo restringida a operador",
                afirm="Solo el operador crea, modifica o elimina productos; el cliente recibe 403 sin efecto.",
                lim="Automático: creación, eliminación y rechazo al cliente (API); la pantalla de administración se prueba una vez de forma manual (P34).",
                riesgo="PUT con stock omitido reinicia el stock al valor por defecto (la pantalla siempre envía el stock).",
                acc="Hacer stock obligatorio en PUT o usar PATCH."),
    "R11": dict(n="Servicios privados no accesibles sin credencial de servicio",
                afirm="Cada servicio privado rechaza con 403 las llamadas directas sin secreto o con secreto incorrecto.",
                lim="Se probó desde la misma máquina; sin aislamiento de red ni TLS (L06); secreto compartido (L03).",
                riesgo="Quien obtenga el secreto compartido accede a todos los servicios.",
                acc="Secretos por tramo, gestor de secretos y red privada."),
    "R12": dict(n="Degradación controlada ante dependencias caídas",
                afirm="Con una dependencia detenida el usuario recibe un error comprensible y el sistema se recupera al reiniciarla.",
                lim="Prueba manual de una sola dependencia (Inventory).",
                riesgo="Otras dependencias no probadas.",
                acc="Repetir con Orders, Payments y Auth."),
    "R13": dict(n="Interfaz responsiva integrada con las APIs reales",
                afirm="Los recorridos de compra y de consulta de pedidos funcionan en escritorio y móvil con el mismo backend.",
                lim="Móvil emulado en el navegador; no se probaron dispositivos físicos.",
                riesgo="Diferencias de navegador/dispositivo no exploradas.",
                acc="Probar en dispositivos reales y otro navegador."),
    "R14": dict(n="Perfil de cliente protegido (Clients)",
                afirm="El titular consulta su perfil sin contraseña; otra cuenta recibe 403.",
                lim="Solo lectura del perfil propio y ajeno; no hay modificación ni baja de perfil.",
                riesgo="Sin operaciones de actualización/eliminación del perfil.",
                acc="Agregar PUT/DELETE de perfil con control de propiedad."),
    "R15": dict(n="Formulario de contacto con mensajería",
                afirm="Un mensaje válido enviado desde el formulario queda registrado en el servidor y solo el operador puede leerlo; los mensajes inválidos se rechazan.",
                lim="El mensaje se guarda en Clients; no se envía correo ni se responde automáticamente (L16).",
                riesgo="Sin límite de tasa ni antispam: el formulario es público (L04).",
                acc="Notificación por correo al operador y límite de envíos."),
    "R16": dict(n="Límite de profundidad de consultas GraphQL",
                afirm="Una consulta que excede la profundidad máxima configurada (5) se rechaza.",
                lim="Solo profundidad; sin límite de costo ni paginación (L05).",
                riesgo="Consultas anchas (muchos campos o alias) no acotadas.",
                acc="Agregar límite de costo y paginación."),
    "R17": dict(n="Alta de cuenta de usuario integrada (Auth y Clients)",
                afirm="Una única operación de registro crea la cuenta (Auth) y el perfil (Clients); rechaza duplicados, datos inválidos y el correo reservado del operador.",
                lim="Las cuentas de prueba creadas no se pueden eliminar desde la API; sin verificación de correo (L15).",
                riesgo="El registro es público y sin límite de intentos (L04).",
                acc="Verificación de correo y límite de tasa."),
}

FLUJOS = {
    "F01": dict(n="Consultar catálogo", req="R01", rol="Visitante", pantalla="index.html / carta.html (catálogo)",
                serv="Gateway -> Inventory (REST)", datos="Lectura de catálogo", crit="Medio",
                ext="Ninguna", ini="Frontend desconectado (retroalimentación E2)"),
    "F02": dict(n="Iniciar y cerrar sesión", req="R02, R03", rol="Visitante, cliente, operador",
                pantalla="Modal de login (index.html); botón Cerrar Sesión (pedidos.html)",
                serv="Gateway -> Auth (REST)", datos="Sesiones (Auth)", crit="Alto",
                ext="Ninguna", ini="Frontend desconectado (retroalimentación E2)"),
    "F03": dict(n="Crear pedido con reserva de stock", req="R04, R05, R06", rol="Cliente",
                pantalla="carrito.html", serv="Gateway -> Orders -> Inventory (REST)",
                datos="Pedidos; stock", crit="Crítico", ext="Ninguna",
                ini="Frontend desconectado (retroalimentación E2)"),
    "F04": dict(n="Pagar pedido (pasarela simulada)", req="R07, R08", rol="Cliente", pantalla="carrito.html",
                serv="Gateway -> Payments -> Orders / Inventory (REST)", datos="Pagos; estado del pedido; stock",
                crit="Crítico", ext="Pasarela de pago: doble de prueba (regla de tarjeta)",
                ini="Frontend desconectado (retroalimentación E2)"),
    "F05": dict(n="Consultar pedidos propios (REST y GraphQL)", req="R09, R16", rol="Cliente, operador",
                pantalla="pedidos.html (Mis Pedidos)", serv="Gateway -> GraphQL -> Orders + Inventory",
                datos="Lectura de pedidos (datos personales)", crit="Alto", ext="Ninguna",
                ini="Frontend desconectado (retroalimentación E2)"),
    "F06": dict(n="Administrar catálogo", req="R10", rol="Operador", pantalla="admin.html (Administración)",
                serv="Gateway -> Inventory (REST)", datos="Catálogo (escritura)", crit="Alto",
                ext="Ninguna", ini="Solo API; la pantalla se agregó en el incremento I7"),
    "F07": dict(n="Perfil de cliente", req="R14", rol="Cliente", pantalla="— (solo API)",
                serv="Gateway -> Clients (REST)", datos="Perfil (nombre, correo)", crit="Medio",
                ext="Ninguna", ini="Solo API"),
    "F08": dict(n="Aislamiento de servicios privados", req="R11", rol="Actor técnico externo", pantalla="—",
                serv="Acceso directo a Inventory, Orders, Clients, Payments, GraphQL, Auth",
                datos="Todos los datos privados", crit="Crítico", ext="Ninguna", ini="Secreto de servicio ya implementado"),
    "F09": dict(n="Degradación ante dependencia caída", req="R12", rol="Todos", pantalla="Mensajes de error de la interfaz",
                serv="Gateway, GraphQL, servicios privados", datos="Disponibilidad", crit="Medio",
                ext="Ninguna", ini="Sin tratamiento sistemático declarado"),
    "F10": dict(n="Interfaz responsiva (compra y pedidos)", req="R13", rol="Cliente", pantalla="index, carta, carrito, pedidos",
                serv="Frontend + Gateway", datos="Experiencia de usuario", crit="Medio",
                ext="Ninguna", ini="Frontend desconectado (retroalimentación E2)"),
    "F11": dict(n="Formulario de contacto", req="R15", rol="Visitante; operador (lectura)", pantalla="contacto.html; admin.html (Mensajes)",
                serv="Gateway -> Clients (REST)", datos="Mensajes de contacto (datos personales)", crit="Bajo",
                ext="Ninguna (sin envío de correo)", ini="Formulario local sin backend; backend agregado en el incremento I8"),
    "F12": dict(n="Alta de cuenta de usuario", req="R17", rol="Visitante", pantalla="registro.html",
                serv="Gateway -> Auth (cuenta) y Clients (perfil)", datos="Cuentas y perfiles",
                crit="Alto", ext="Ninguna", ini="Alta de Auth y perfil de Clients no unificados; ruta única en el incremento I9"),
}

_T = []


def T(tid, nombre, flujo, req, pre, proc, esp, ver, tipo="auto", fn=None, ca=""):
    _T.append(dict(id=tid, nombre=nombre, flujo=flujo, req=req, pre=pre, proc=proc, esp=esp, ver=ver,
                   tipo=tipo, fn=fn, ca=ca))


T("P01", "Catálogo público sin sesión", "F01", ["R01"],
  "Seed cargado; sin sesión.", "GET /api/products sin cabecera Authorization.",
  "HTTP 200; lista no vacía; cada ítem con id, nombre, precio (entero), stock (entero) e img; sin campos de credenciales.",
  "Solicitud y respuesta registradas (E-RUN-P01-1); contraste con la interfaz en P27.", fn="t_p01",
  ca="GET /api/products sin credenciales devuelve 200 con lista no vacía de productos con los campos acordados.")
T("P02", "Login válido (operador y cliente)", "F02", ["R02"],
  "Cuenta operador y cuenta cliente de prueba existentes.", "POST /api/login con credenciales válidas de cada rol.",
  "HTTP 200; token_type bearer; access_token presente (no se guarda); expires_in > 0; rol operador/cliente; sin password ni hash.",
  "Respuesta registrada con el token enmascarado.", fn="t_p02",
  ca="Login válido devuelve 200, token bearer, expiración positiva y rol correcto, sin credenciales en la respuesta.")
T("P03", "Login inválido", "F02", ["R02"],
  "Cuenta cliente de prueba.", "POST /api/login con clave errónea y con usuario inexistente.",
  "HTTP 401 en ambos casos con el mismo mensaje (no se enumeran usuarios).", "Respuestas registradas.", fn="t_p03",
  ca="Credenciales inválidas o usuario inexistente devuelven 401 con el mismo mensaje.")
T("P04", "Operación protegida sin sesión válida", "F02", ["R02"],
  "Sin sesión.",
  "(a) POST /api/orders sin token; (b) GET /api/orders/{email} sin token; (c) POST /api/payments con token inventado.",
  "HTTP 401 en las tres solicitudes; no se crea pedido ni pago.", "Respuestas registradas; ausencia de efectos contrastada con P08.",
  fn="t_p04", ca="Operaciones protegidas sin token o con token inválido devuelven 401.")
T("P05", "Revocación de token por logout", "F02", ["R03"],
  "Cliente de prueba.",
  "Login; GET /api/orders/{email} (200); POST /api/logout con el token; repetir el GET; repetir el logout.",
  "Antes del logout 200; después GET 401 y segundo logout 401.", "Secuencia completa registrada en una misma ejecución.",
  fn="t_p05", ca="Tras cerrar sesión el token deja de ser válido y un segundo cierre se rechaza.")
T("P06", "Cliente no administra el catálogo", "F06", ["R10"],
  "Cliente de prueba; producto de referencia.", "Con token de cliente: POST /api/products; PUT y DELETE /api/products/{id}.",
  "HTTP 403 en las tres; el producto de referencia no cambia.", "Catálogo leído antes y después (verificación independiente).",
  fn="t_p06", ca="Un cliente no crea, modifica ni elimina productos (403) y el catálogo queda intacto.")
T("P07", "Operador crea y elimina producto", "F06", ["R10"],
  "Cuenta operador.", "POST /api/products (producto temporal); GET catálogo; DELETE; GET catálogo.",
  "201 y producto presente; 204 y producto ausente.", "Lectura posterior del catálogo en ambos extremos.", fn="t_p07",
  ca="El operador crea (201) y elimina (204) un producto y el catálogo refleja ambos cambios.")
T("P08", "Pedido válido con reserva de stock", "F03", ["R04"],
  "Cliente 1; stock inicial s0 del producto de referencia.",
  "POST /api/orders (1 unidad, total correcto, clave única); GET catálogo; GET /api/orders/{email}.",
  "HTTP 200; estado pendiente; total igual al precio de catálogo; stock s0-1; el pedido aparece después con el mismo total y estado.",
  "Stock antes y después; lectura posterior independiente de la respuesta.", fn="t_p08",
  ca="Un pedido válido responde 200 pendiente, descuenta una unidad y es legible después por su dueño.")
T("P09", "Precios alterados desde el cliente", "F03", ["R05"],
  "Cliente 1; stock s0.",
  "(a) POST /api/orders con total=1; (b) con precio de ítem=1 y total correcto; (c) pedido sin ítems.",
  "(a) 400 y stock sin cambio; (b) 400, o 200 con el precio persistido igual al del catálogo; (c) 400.",
  "Stock antes y después; lectura posterior del pedido de (b).", fn="t_p09",
  ca="Un total alterado o un pedido vacío se rechazan sin variar stock; un precio de ítem alterado se rechaza o se persiste con el precio real.")
T("P10", "Idempotencia de pedido", "F03", ["R06"],
  "Clientes 1 y 2; stock s0.",
  "El cliente 1 envía dos veces el mismo POST /api/orders con la misma idempotency_key; luego el cliente 2 usa esa misma clave con su propio correo.",
  "Ambos envíos del cliente 1 devuelven 200 con el mismo id y descuentan una sola unidad; el cliente 2 recibe un pedido propio distinto (no el del cliente 1).",
  "Stock antes y después; ids y correo del pedido comparados.",
  fn="t_p10", ca="La misma idempotency_key devuelve el mismo pedido y descuenta stock una sola vez, sin cruzar clientes.")
T("P11", "Stock insuficiente con reversión del lote", "F03", ["R04"],
  "Operador crea un producto temporal con stock 1.",
  "Cliente 1 pide 2 unidades (2 ítems iguales) del producto temporal; leer stock; eliminar el producto temporal.",
  "HTTP 400 con mensaje de stock insuficiente; el stock sigue en 1 (reversión del lote).", "Stock leído tras el rechazo.",
  fn="t_p11", ca="Un lote sin stock suficiente se rechaza (400) y el stock queda sin cambios.")
T("P12", "Pedido a nombre de otro usuario", "F03", ["R04", "R09"],
  "Clientes 1 y 2; stock s0.", "Con token del cliente 1: POST /api/orders con cliente_email del cliente 2.",
  "HTTP 403; el stock no cambia.", "Stock antes y después.", fn="t_p12",
  ca="Un cliente no crea pedidos a nombre de otro (403).")
T("P13", "Lectura de pedidos propios y ajenos (REST)", "F05", ["R09"],
  "Cliente 1 con al menos un pedido.", "Cliente 1 lee GET /api/orders/{cliente1}; el cliente 2 lee el mismo recurso.",
  "200 con lista para el titular; 403 para el cliente 2 sin datos de pedidos en el cuerpo.", "Cuerpos de respuesta revisados.",
  fn="t_p13", ca="Un cliente lee sus pedidos (200) y no los de otro (403).")
T("P14", "Pago exitoso", "F04", ["R07"],
  "Cliente 1 con pedido pendiente.",
  "POST /api/payments con monto correcto y tarjeta aceptada; GET /api/orders/{email}; GET catálogo.",
  "HTTP 200 con estado aprobado; el pedido pasa a pagado; el stock no cambia respecto de la reserva.",
  "Estado del pedido y stock leídos de forma independiente.", fn="t_p14",
  ca="Un pago válido responde 200 aprobado, el pedido queda pagado y el stock no cambia.")
T("P15", "Pago con datos alterados", "F04", ["R07"],
  "Cliente 1 con pedido pendiente.",
  "(a) POST /api/payments con monto=1; (b) con order_id mal formado.",
  "(a) 400 y el pedido sigue pendiente; (b) 400.", "Estado del pedido leído después.", fn="t_p15",
  ca="Un pago con monto distinto al total o con id inválido se rechaza (400) sin cambiar el pedido.")
T("P16", "Pago rechazado y compensación de stock", "F04", ["R08"],
  "Cliente 1; stock s0.",
  "Crear pedido; POST /api/payments con tarjeta que termina en 0000; leer stock y estado del pedido.",
  "HTTP 400; stock vuelve a s0; el pedido queda rechazado.", "Stock antes del pedido, tras el pedido y tras el rechazo.",
  fn="t_p16", ca="Un pago rechazado devuelve el stock reservado y marca el pedido rechazado.")
T("P17", "Reintento de pago sin efectos duplicados", "F04", ["R07", "R08"],
  "Cliente 1.",
  "(A) Pedido pagado; repetir el pago. (B) Pedido rechazado; repetir el pago rechazado y leer stock.",
  "(A) 409 y stock sin cambio; (B) 409 y el stock no aumenta por segunda vez.", "Stock leído entre intentos.",
  fn="t_p17", ca="Reintentar el pago de un pedido pagado o rechazado se rechaza (409) sin efectos adicionales.")
T("P18", "Pago de pedido ajeno", "F04", ["R07", "R09"],
  "Pedido pendiente del cliente 1.", "Con token del cliente 2: POST /api/payments sobre el pedido del cliente 1.",
  "HTTP 403; el pedido sigue pendiente.", "Estado leído por el titular.", fn="t_p18",
  ca="Un cliente no puede pagar un pedido ajeno (403).")
T("P19", "Agregación GraphQL de pedido propio", "F05", ["R09"],
  "Cliente 1 con pedido.", "POST /graphql: getPedidoConDetalles y getPedidosCliente con token del cliente 1.",
  "Sin errores; productos_detallados incluye el producto del pedido con stock entero; el pedido figura en la lista.",
  "Contraste con la lectura REST de P13.", fn="t_p19",
  ca="getPedidoConDetalles devuelve el pedido propio con datos de Inventory sin errores.")
T("P20", "GraphQL: recurso ajeno", "F05", ["R09"],
  "Pedido del cliente 1.", "Con token del cliente 2: getPedidoConDetalles y getPedidosCliente del cliente 1.",
  "Respuesta con errors (permiso) y sin datos del pedido.", "Cuerpo revisado: no contiene el id del pedido.", fn="t_p20",
  ca="La consulta GraphQL de recursos ajenos devuelve error de autorización sin revelar datos.")
T("P21", "Acceso directo a servicios privados", "F08", ["R11"],
  "Servicios en ejecución en esta máquina.",
  "Llamada directa a Inventory, Orders, Clients, Payments, GraphQL y Auth/introspect: (a) sin secreto; (b) con secreto incorrecto.",
  "HTTP 403 en las 12 solicitudes.", "Respuestas registradas; si un servicio no responde la prueba queda bloqueada.",
  fn="t_p21", ca="Cada servicio privado rechaza con 403 las llamadas directas sin secreto o con secreto incorrecto.")
T("P22", "Perfil de cliente (Clients)", "F07", ["R14"],
  "Cuentas cliente 1 y 2.", "POST /api/clients (perfil); GET propio; GET ajeno.",
  "Perfil creado (201) o ya existente; el titular lo lee (200) sin password; el cliente 2 recibe 403.",
  "Cuerpos revisados.", fn="t_p22", ca="El perfil se crea, el titular lo lee sin contraseña y otra cuenta recibe 403.")
T("P23", "GraphQL: límite de profundidad", "F05", ["R16"],
  "Límite de profundidad 5 configurado en el GraphQL Gateway.",
  "POST /graphql con una consulta de profundidad 8 (introspección anidada).",
  "Rechazo con mensaje de profundidad máxima; sin datos.", "Cuerpo de respuesta registrado.", fn="t_p23",
  ca="Una consulta que excede la profundidad máxima configurada se rechaza.")
T("P24", "Operador consulta pedidos de un cliente", "F05", ["R09"],
  "Cuenta operador; pedido del cliente 1.",
  "Con token de operador: GET /api/orders/{cliente1} y getPedidosCliente(cliente1) por GraphQL.",
  "HTTP 200 con el pedido del cliente 1 en ambas vías.", "Comparación con el pedido creado en la preparación.",
  fn="t_p24", ca="El operador, por su rol, consulta pedidos de un cliente (REST y GraphQL).")
T("P25", "Dependencia privada caída: catálogo", "F09", ["R12"],
  "Sistema levantado; se puede detener Inventory.",
  "1) Detener Inventory (:9200). 2) Abrir el catálogo y ejecutar GET /api/products. 3) Reiniciar Inventory. 4) Recargar.",
  "Con Inventory detenido: error controlado (502/503) con mensaje comprensible en la interfaz; tras reiniciar, el catálogo vuelve a cargar.",
  "Capturas de interfaz y respuesta HTTP; extracto del log del gateway.", tipo="manual",
  ca="Con Inventory detenido el catálogo responde con error controlado y se recupera al reiniciarlo.")
T("P26", "Dependencia caída: GraphQL", "F09", ["R12"],
  "Pedido propio existente; Inventory detenible.",
  "Con Inventory detenido, abrir Mis Pedidos o ejecutar getPedidoConDetalles.",
  "El resultado no se presenta como información completa: error o indicador explícito.",
  "Capturas de interfaz y de la respuesta GraphQL.", tipo="manual",
  ca="Con Inventory detenido, el detalle del pedido no se presenta como información completa.")
T("P27", "Compra completa en escritorio", "F10", ["R13"],
  "Cliente con sesión; viewport 1366x768; navegador declarado.",
  "Catálogo, agregar producto, carrito, Proceder al pago; anotar mensaje y n.º de pedido; consultar GET /api/orders/{email} y el stock.",
  "Mensaje de éxito solo si el servidor aprobó el pago; pedido persistido; stock disminuido en 1; coherencia interfaz-API.",
  "Capturas de interfaz + consulta posterior independiente; mismo n.º de pedido en ambas fuentes.", tipo="manual",
  ca="En escritorio el recorrido de compra muestra mensajes acordes al servidor y el pedido queda registrado.")
T("P28", "Compra completa en móvil (emulado)", "F10", ["R13"],
  "Cliente con sesión; viewport emulado 390x844.", "Igual que P27.",
  "Igual que P27, con la interfaz usable en el viewport móvil.",
  "Capturas con el viewport visible + consulta posterior.", tipo="manual",
  ca="En móvil emulado el recorrido de compra funciona con el mismo resultado que en escritorio.")
T("P29", "Mis Pedidos (GraphQL) en escritorio", "F10", ["R13"],
  "Cliente con pedidos; viewport 1366x768.", "Abrir Mis Pedidos; comparar con GET /api/orders/{email}.",
  "Se muestran los pedidos del usuario; id, estado y total coinciden con la API; ningún pedido ajeno.",
  "Captura de la pantalla + captura de la consulta REST.", tipo="manual",
  ca="Mis Pedidos muestra los pedidos del usuario desde GraphQL coherentes con la API en escritorio.")
T("P30", "Mis Pedidos (GraphQL) en móvil", "F10", ["R13"],
  "Cliente con pedidos; viewport 390x844.", "Igual que P29.", "Igual que P29 en viewport móvil.",
  "Captura con viewport visible.", tipo="manual",
  ca="Mis Pedidos funciona en móvil emulado con el mismo resultado.")
T("P31", "Acceso sin sesión y cierre de sesión en la interfaz", "F10", ["R13"],
  "Sin sesión; luego cliente con sesión.",
  "(a) Abrir pedidos.html sin sesión. (b) Iniciar sesión, abrir Mis Pedidos, pulsar Cerrar Sesión y volver a pedidos.html.",
  "(a) Redirige al inicio sin mostrar datos. (b) Tras cerrar sesión no se muestran pedidos.",
  "Capturas de ambos pasos.", tipo="manual",
  ca="Sin sesión o tras cerrar sesión, Mis Pedidos no muestra datos.")

T("P32", "Contacto: envío, validación y lectura por el operador", "F11", ["R15"],
  "Cliente 1 y operador con sesión; servicio Clients en ejecución.",
  "(a) POST /api/contact con un mensaje válido y una marca única; (b) POST con datos inválidos; (c) GET /api/contact sin sesión; (d) con token de cliente; (e) con token de operador.",
  "(a) 201 con id; (b) 400 o 422; (c) 401; (d) 403 sin el contenido del mensaje; (e) 200 y la lista contiene el mensaje de (a).",
  "Lectura posterior del operador (verificación independiente del envío).", fn="t_p32",
  ca="Un mensaje válido se registra (201) y solo el operador lo lee; los inválidos se rechazan y sin permiso no hay acceso.")
T("P33", "Alta de cuenta unificada (Auth + Clients)", "F12", ["R17"],
  "Sin sesión; correo nuevo único por ejecución.",
  "(a) POST /api/register con datos válidos; (b) login con la cuenta nueva; (c) GET /api/clients/{email} propio y ajeno; (d) repetir el alta; (e) correo del operador; (f) contraseña corta.",
  "(a) 201; (b) 200 con rol cliente; (c) 200 sin password para el titular y 403 para un perfil ajeno; (d) 400; (e) 403; (f) 400.",
  "Lectura del perfil creado con el token de la cuenta nueva.", fn="t_p33",
  ca="Una sola operación de registro crea cuenta y perfil; rechaza duplicados, el correo reservado y datos inválidos.")
T("P34", "Administración de catálogo desde la interfaz", "F06", ["R10"],
  "Cuenta operador y cuenta cliente; admin.html disponible; viewport 1366x768.",
  "1) Abrir admin.html con sesión de cliente. 2) Cerrar sesión e ingresar como operador. 3) Crear un producto temporal; verlo en el catálogo público. 4) Editarlo (precio y stock). 5) Eliminarlo.",
  "El cliente no accede al panel; el operador crea, edita y elimina; el catálogo público y GET /api/products reflejan cada cambio.",
  "Capturas del panel y del catálogo + consulta posterior independiente por API.", tipo="manual",
  ca="El operador administra el catálogo desde la interfaz y el cliente no accede al panel; el catálogo refleja los cambios.")
T("P35", "Contacto y registro desde la interfaz", "F11", ["R15", "R17"],
  "Visitante sin sesión; operador disponible; viewport 1366x768.",
  "1) En contacto.html enviar un mensaje inválido y uno válido. 2) Como operador, abrir admin.html > Mensajes. 3) En registro.html crear una cuenta nueva. 4) Iniciar sesión con ella.",
  "El mensaje de éxito aparece solo tras la confirmación del servidor; el operador ve el mensaje; la cuenta nueva permite iniciar sesión.",
  "Capturas de cada paso + P32 y P33 (contraste con la API).", tipo="manual",
  ca="Los formularios de contacto y de registro operan contra el servidor y el resultado visible coincide con lo registrado.")

for _t in _T:
    _t["ca"] = _t["ca"] or ""
    _t["ca_id"] = "CA" + _t["id"][1:]
TESTS = _T
META = {t["id"]: t for t in TESTS}


# --------------------------------------------------------------------------------------
# Infraestructura de ejecución
# --------------------------------------------------------------------------------------
class Blocked(Exception):
    """La prueba no pudo ejecutarse (dependencia inaccesible o capacidad ausente)."""


class NotExecuted(Exception):
    """La prueba estaba planificada pero no se ejecutó (con motivo)."""


def ahora():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _mask(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("password", "password_hash", "token", "access_token"):
                out[k] = "***"
            elif k == "tarjeta" and isinstance(v, str):
                out[k] = "****" + v[-4:]
            else:
                out[k] = _mask(v)
        return out
    if isinstance(obj, list):
        return [_mask(x) for x in obj]
    return obj


def _short(txt, n=1200):
    txt = txt if isinstance(txt, str) else json.dumps(txt, ensure_ascii=False)
    return txt if len(txt) <= n else txt[:n] + f"... [recortado, {len(txt)} caracteres]"


class Ctx:
    """Contexto de una prueba: registra cada solicitud/respuesta depurada."""

    def __init__(self, run, tid):
        self.run, self.tid, self.calls, self.n = run, tid, [], 0
        self.http = httpx.Client(timeout=10.0)

    def call(self, method, url, token=None, body=None, headers=None):
        self.n += 1
        cid = f"{self.run}-{self.tid}-{self.n}"
        h = {"X-Correlation-ID": cid}
        if token:
            h["Authorization"] = f"Bearer {token}"
        if headers:
            h.update(headers)
        rec = {"id": f"E-{cid}", "hora": ahora(), "metodo": method, "url": url,
               "cuerpo_enviado": _mask(body) if body is not None else None,
               "auth": "Bearer ***" if token else None}
        t0 = time.perf_counter()
        try:
            r = self.http.request(method, url, json=body, headers=h)
        except httpx.TransportError as e:
            rec["error"] = f"{type(e).__name__}"
            self.calls.append(rec)
            raise Blocked(f"sin conexión con {url} ({type(e).__name__})")
        rec["estado_http"] = r.status_code
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
        try:
            rec["respuesta"] = _short(json.dumps(_mask(r.json()), ensure_ascii=False))
        except ValueError:
            rec["respuesta"] = _short(r.text, 300)
        self.calls.append(rec)
        return r

    def close(self):
        self.http.close()


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


S = {}  # estado compartido de la ejecución (tokens, producto de referencia, instantánea)


def login(c, user, pw):
    r = c.call("POST", f"{GATEWAY}/api/login", body={"username": user, "password": pw})
    check(r.status_code == 200, f"login de {user} devolvió HTTP {r.status_code}")
    return r.json()["access_token"]


def catalogo(c):
    r = c.call("GET", f"{GATEWAY}/api/products")
    check(r.status_code == 200, f"catálogo HTTP {r.status_code}")
    return r.json()


def stock_now(c, pid):
    for p in catalogo(c):
        if p["id"] == pid:
            return p["stock"]
    raise AssertionError(f"producto {pid} no está en el catálogo")


def pedidos_de(c, token, email):
    r = c.call("GET", f"{GATEWAY}/api/orders/{email}", token=token)
    check(r.status_code == 200, f"lectura de pedidos de {email}: HTTP {r.status_code}")
    return r.json()


def estado_pedido(c, token, email, oid):
    for o in pedidos_de(c, token, email):
        if o["id"] == oid:
            return o["estado"]
    raise AssertionError(f"pedido {oid} no aparece en la lectura posterior")


def nueva_orden(c, token, email, pid, key, total=None, precio_item=None, cantidad=1):
    ref = S["catalogo"][pid]
    precio = ref["precio"] if precio_item is None else precio_item
    items = [{"id": pid, "nombre": ref["nombre"], "precio": precio} for _ in range(cantidad)]
    body = {"cliente_email": email, "items": items,
            "total": ref["precio"] * cantidad if total is None else total, "idempotency_key": key}
    return c.call("POST", f"{GATEWAY}/api/orders", token=token, body=body)


def clave(c, etiqueta):
    return f"{c.run}-{etiqueta}-{uuid.uuid4().hex[:10]}"


def pagar(c, token, oid, monto, tarjeta=CARD_OK):
    return c.call("POST", f"{GATEWAY}/api/payments", token=token,
                  body={"order_id": oid, "monto": monto, "tarjeta": tarjeta})


def gql(c, token, query, variables):
    return c.call("POST", f"{GATEWAY}/graphql", token=token, body={"query": query, "variables": variables})


Q_DETALLE = ("query($id:String!,$e:String!){ getPedidoConDetalles(id:$id,email:$e)"
             "{ id estado total items{ id nombre precio } productos_detallados{ id nombre stock } } }")
Q_LISTA = "query($e:String!){ getPedidosCliente(email:$e){ id estado total } }"


# ------------------------------- pruebas automatizadas --------------------------------
def t_p01(c):
    data = catalogo(c)
    check(isinstance(data, list) and data, "la lista de productos está vacía")
    for p in data:
        check(all(k in p for k in ("id", "nombre", "precio", "stock", "img")), f"faltan campos en {p}")
        check(isinstance(p["precio"], int) and isinstance(p["stock"], int), "precio/stock no son enteros")
        check(not any(k in p for k in ("password", "password_hash", "token")), "el catálogo expone credenciales")
    return f"{len(data)} productos con id, nombre, precio, stock e img; sin credenciales"


def t_p02(c):
    for user, pw, rol in ((ADMIN_USER, ADMIN_PASS, "operador"), (C1, CLIENT_PASS, "cliente")):
        r = c.call("POST", f"{GATEWAY}/api/login", body={"username": user, "password": pw})
        check(r.status_code == 200, f"{user}: HTTP {r.status_code}")
        b = r.json()
        check(b.get("token_type") == "bearer" and b.get("access_token"), f"{user}: sin token bearer")
        check(isinstance(b.get("expires_in"), int) and b["expires_in"] > 0, f"{user}: expires_in inválido")
        check(b.get("rol") == rol, f"{user}: rol {b.get('rol')} (esperado {rol})")
        check("password" not in b and "password_hash" not in b, f"{user}: la respuesta contiene credenciales")
    return "operador y cliente obtienen token bearer, expiración y rol; sin credenciales en la respuesta"


def t_p03(c):
    r1 = c.call("POST", f"{GATEWAY}/api/login", body={"username": C1, "password": "clave-incorrecta-e3"})
    r2 = c.call("POST", f"{GATEWAY}/api/login", body={"username": "no.existe.e3@example.cl", "password": "x1y2z3w4"})
    check(r1.status_code == 401 and r2.status_code == 401, f"HTTP {r1.status_code} y {r2.status_code} (esperado 401/401)")
    check(r1.json().get("detail") == r2.json().get("detail"), "los mensajes difieren (enumeración de usuarios)")
    return "401 en ambos casos con el mismo mensaje"


def t_p04(c):
    pid = S["pid"]
    ref = S["catalogo"][pid]
    ra = c.call("POST", f"{GATEWAY}/api/orders", body={
        "cliente_email": C1, "items": [{"id": pid, "nombre": ref["nombre"], "precio": ref["precio"]}],
        "total": ref["precio"], "idempotency_key": clave(c, "p04")})
    rb = c.call("GET", f"{GATEWAY}/api/orders/{C1}")
    rc = c.call("POST", f"{GATEWAY}/api/payments", token="token-inventado-e3",
                body={"order_id": "0" * 24, "monto": 1})
    codes = (ra.status_code, rb.status_code, rc.status_code)
    check(codes == (401, 401, 401), f"HTTP {codes} (esperado 401,401,401)")
    return "sin token, y con token inventado: 401 en las tres solicitudes"


def t_p05(c):
    tok = login(c, C1, CLIENT_PASS)
    r1 = c.call("GET", f"{GATEWAY}/api/orders/{C1}", token=tok)
    check(r1.status_code == 200, f"antes del logout HTTP {r1.status_code}")
    r2 = c.call("POST", f"{GATEWAY}/api/logout", body={"token": tok})
    check(r2.status_code == 200, f"logout HTTP {r2.status_code}")
    r3 = c.call("GET", f"{GATEWAY}/api/orders/{C1}", token=tok)
    check(r3.status_code == 401, f"con el token revocado HTTP {r3.status_code} (esperado 401)")
    r4 = c.call("POST", f"{GATEWAY}/api/logout", body={"token": tok})
    check(r4.status_code == 401, f"segundo logout HTTP {r4.status_code} (esperado 401)")
    return "200 antes del logout; 401 con el token revocado; segundo logout 401"


def t_p06(c):
    pid = S["pid"]
    antes = [p for p in catalogo(c) if p["id"] == pid][0]
    body = {"nombre": "intruso-e3", "precio": 1, "img": "img/x.jpg", "stock": 999}
    codes = (c.call("POST", f"{GATEWAY}/api/products", token=S["c1"], body=body).status_code,
             c.call("PUT", f"{GATEWAY}/api/products/{pid}", token=S["c1"], body=body).status_code,
             c.call("DELETE", f"{GATEWAY}/api/products/{pid}", token=S["c1"]).status_code)
    check(codes == (403, 403, 403), f"HTTP {codes} (esperado 403,403,403)")
    despues = [p for p in catalogo(c) if p["id"] == pid][0]
    check(antes == despues, "el producto de referencia cambió tras los intentos")
    return "403 en POST/PUT/DELETE; producto de referencia idéntico antes y después"


def t_p07(c):
    body = {"nombre": "__E3 producto temporal", "precio": 1000, "img": "img/e3.jpg", "stock": 3}
    r = c.call("POST", f"{GATEWAY}/api/products", token=S["admin"], body=body)
    check(r.status_code == 201, f"creación HTTP {r.status_code}")
    nid = r.json()["id"]
    borrado = False
    try:
        check(any(p["id"] == nid for p in catalogo(c)), "el producto creado no aparece en el catálogo")
        d = c.call("DELETE", f"{GATEWAY}/api/products/{nid}", token=S["admin"])
        check(d.status_code == 204, f"eliminación HTTP {d.status_code}")
        borrado = True
        check(not any(p["id"] == nid for p in catalogo(c)), "el producto eliminado sigue en el catálogo")
    finally:
        if not borrado:
            c.call("DELETE", f"{GATEWAY}/api/products/{nid}", token=S["admin"])
    return "creado (201), visible; eliminado (204), ausente"


def t_p08(c):
    pid = S["pid"]
    s0 = stock_now(c, pid)
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p08"))
    check(r.status_code == 200, f"HTTP {r.status_code}: {r.text[:150]}")
    o = r.json()
    check(o["estado"] == "pendiente", f"estado {o['estado']}")
    check(o["total"] == S["catalogo"][pid]["precio"], "total distinto al precio de catálogo")
    s1 = stock_now(c, pid)
    check(s1 == s0 - 1, f"stock {s0} -> {s1} (esperado {s0 - 1})")
    previos = [x for x in pedidos_de(c, S["c1"], C1) if x["id"] == o["id"]]
    check(previos and previos[0]["total"] == o["total"] and previos[0]["estado"] == "pendiente",
          "la lectura posterior no coincide con la respuesta")
    return f"pedido {o['id']} pendiente, total {o['total']}; stock {s0} -> {s1}; lectura posterior coincide"


def t_p09(c):
    pid = S["pid"]
    real = S["catalogo"][pid]["precio"]
    s0 = stock_now(c, pid)
    ra = nueva_orden(c, S["c1"], C1, pid, clave(c, "p09a"), total=1)
    check(ra.status_code == 400, f"(a) HTTP {ra.status_code} (esperado 400)")
    check(stock_now(c, pid) == s0, "(a) el stock cambió pese al rechazo")
    rv = c.call("POST", f"{GATEWAY}/api/orders", token=S["c1"], body={
        "cliente_email": C1, "items": [], "total": 0, "idempotency_key": clave(c, "p09c")})
    check(rv.status_code == 400, f"(c) pedido vacío HTTP {rv.status_code} (esperado 400)")
    rb = nueva_orden(c, S["c1"], C1, pid, clave(c, "p09b"), precio_item=1)
    if rb.status_code == 200:
        oid = rb.json()["id"]
        guardado = [x for x in pedidos_de(c, S["c1"], C1) if x["id"] == oid][0]["items"][0]["precio"]
        check(guardado == real, f"(b) se persistió el precio de ítem {guardado} enviado por el cliente (real {real})")
        return f"(a) total=1 rechazado (400); (b) aceptado con precio persistido {guardado} = catálogo; (c) pedido vacío 400"
    check(rb.status_code == 400, f"(b) HTTP {rb.status_code}")
    return "(a) total=1 rechazado (400); (b) precio de ítem alterado rechazado (400); (c) pedido vacío 400"


def t_p10(c):
    pid = S["pid"]
    s0 = stock_now(c, pid)
    k = clave(c, "p10")
    r1 = nueva_orden(c, S["c1"], C1, pid, k)
    r2 = nueva_orden(c, S["c1"], C1, pid, k)
    check(r1.status_code == 200 and r2.status_code == 200, f"HTTP {r1.status_code}/{r2.status_code}")
    check(r1.json()["id"] == r2.json()["id"], "se crearon dos pedidos distintos con la misma clave")
    s1 = stock_now(c, pid)
    check(s1 == s0 - 1, f"stock {s0} -> {s1} (esperado un único descuento)")
    r3 = nueva_orden(c, S["c2"], C2, pid, k)
    check(r3.status_code == 200, f"cliente 2 con la misma clave: HTTP {r3.status_code}")
    check(r3.json()["id"] != r1.json()["id"] and r3.json()["cliente_email"] == C2,
          "el cliente 2 recibió el pedido del cliente 1 al reutilizar la clave")
    return f"mismo pedido {r1.json()['id']} en ambos envíos; stock {s0} -> {s1}; el cliente 2 obtiene un pedido propio distinto"


def t_p11(c):
    body = {"nombre": "__E3 stock 1", "precio": 1000, "img": "img/e3.jpg", "stock": 1}
    r = c.call("POST", f"{GATEWAY}/api/products", token=S["admin"], body=body)
    check(r.status_code == 201, f"creación del producto temporal HTTP {r.status_code}")
    nid = r.json()["id"]
    try:
        item = {"id": nid, "nombre": body["nombre"], "precio": 1000}
        ro = c.call("POST", f"{GATEWAY}/api/orders", token=S["c1"], body={
            "cliente_email": C1, "items": [item, item], "total": 2000, "idempotency_key": clave(c, "p11")})
        check(ro.status_code == 400, f"HTTP {ro.status_code} (esperado 400): {ro.text[:150]}")
        check("tock" in ro.text, "el mensaje no indica stock insuficiente")
        s = stock_now(c, nid)
        check(s == 1, f"stock {s} tras el rechazo (esperado 1: reversión del lote)")
    finally:
        c.call("DELETE", f"{GATEWAY}/api/products/{nid}", token=S["admin"])
    return "400 por stock insuficiente; stock del producto temporal sigue en 1"


def t_p12(c):
    pid = S["pid"]
    s0 = stock_now(c, pid)
    r = nueva_orden(c, S["c1"], C2, pid, clave(c, "p12"))
    check(r.status_code == 403, f"HTTP {r.status_code} (esperado 403)")
    check(stock_now(c, pid) == s0, "el stock cambió pese al rechazo")
    return "403; el stock no cambió"


def t_p13(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p13"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    oid = r.json()["id"]
    propios = pedidos_de(c, S["c1"], C1)
    check(any(o["id"] == oid for o in propios), "el titular no ve su pedido")
    ajeno = c.call("GET", f"{GATEWAY}/api/orders/{C1}", token=S["c2"])
    check(ajeno.status_code == 403, f"cliente 2 HTTP {ajeno.status_code} (esperado 403)")
    check(oid not in ajeno.text, "el cuerpo de la respuesta 403 revela datos del pedido")
    return f"titular 200 ({len(propios)} pedidos); cliente 2 recibe 403 sin datos"


def t_p14(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p14"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    o = r.json()
    s1 = stock_now(c, pid)
    p = pagar(c, S["c1"], o["id"], o["total"])
    check(p.status_code == 200, f"pago HTTP {p.status_code}: {p.text[:150]}")
    check(p.json().get("estado") == "aprobado", f"estado de pago {p.json().get('estado')}")
    est = estado_pedido(c, S["c1"], C1, o["id"])
    check(est == "pagado", f"estado del pedido tras el pago: {est} (esperado pagado)")
    check(stock_now(c, pid) == s1, "el stock cambió tras un pago aprobado")
    return f"pago aprobado; pedido {o['id']} en estado pagado; stock sin cambios ({s1})"


def t_p15(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p15"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    o = r.json()
    ra = pagar(c, S["c1"], o["id"], 1)
    check(ra.status_code == 400, f"(a) HTTP {ra.status_code} (esperado 400)")
    est = estado_pedido(c, S["c1"], C1, o["id"])
    check(est == "pendiente", f"(a) el pedido quedó {est} (esperado pendiente)")
    rb = pagar(c, S["c1"], "no-es-un-id", o["total"])
    check(rb.status_code == 400, f"(b) HTTP {rb.status_code} (esperado 400)")
    return "(a) monto=1 rechazado y pedido sigue pendiente; (b) order_id inválido rechazado (400)"


def t_p16(c):
    pid = S["pid"]
    s0 = stock_now(c, pid)
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p16"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    o = r.json()
    s1 = stock_now(c, pid)
    check(s1 == s0 - 1, f"preparación: stock {s0} -> {s1}")
    p = pagar(c, S["c1"], o["id"], o["total"], CARD_FAIL)
    check(p.status_code == 400, f"HTTP {p.status_code} (esperado 400)")
    s2 = stock_now(c, pid)
    check(s2 == s0, f"stock tras el rechazo {s2} (esperado {s0})")
    est = estado_pedido(c, S["c1"], C1, o["id"])
    check(est == "rechazado", f"estado del pedido {est} (esperado rechazado)")
    return f"400; stock {s0} -> {s1} (reserva) -> {s2} (compensación); pedido rechazado"


def t_p17(c):
    pid = S["pid"]
    ra = nueva_orden(c, S["c1"], C1, pid, clave(c, "p17a"))
    check(ra.status_code == 200, f"preparación A: HTTP {ra.status_code}")
    oa = ra.json()
    check(pagar(c, S["c1"], oa["id"], oa["total"]).status_code == 200, "preparación A: el primer pago no fue aprobado")
    sa = stock_now(c, pid)
    r2 = pagar(c, S["c1"], oa["id"], oa["total"])
    check(r2.status_code == 409, f"(A) segundo pago HTTP {r2.status_code} (esperado 409)")
    check(stock_now(c, pid) == sa, "(A) el stock cambió tras el segundo pago")
    rb = nueva_orden(c, S["c1"], C1, pid, clave(c, "p17b"))
    check(rb.status_code == 200, f"preparación B: HTTP {rb.status_code}")
    ob = rb.json()
    check(pagar(c, S["c1"], ob["id"], ob["total"], CARD_FAIL).status_code == 400, "preparación B: primer rechazo inesperado")
    sb = stock_now(c, pid)
    r4 = pagar(c, S["c1"], ob["id"], ob["total"], CARD_FAIL)
    check(r4.status_code == 409, f"(B) reintento HTTP {r4.status_code} (esperado 409)")
    check(stock_now(c, pid) == sb, "(B) el stock volvió a aumentar en el reintento (restitución duplicada)")
    return "(A) segundo pago 409, stock estable; (B) reintento tras rechazo 409, stock sin segunda restitución"


def t_p18(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p18"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    o = r.json()
    p = pagar(c, S["c2"], o["id"], o["total"])
    check(p.status_code == 403, f"HTTP {p.status_code} (esperado 403)")
    est = estado_pedido(c, S["c1"], C1, o["id"])
    check(est == "pendiente", f"el pedido quedó {est} (esperado pendiente)")
    return "403; el pedido del cliente 1 sigue pendiente"


def t_p19(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p19"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    oid = r.json()["id"]
    g = gql(c, S["c1"], Q_DETALLE, {"id": oid, "e": C1})
    check(g.status_code == 200, f"HTTP {g.status_code}")
    b = g.json()
    check("errors" not in b, f"errores GraphQL: {_short(b.get('errors'), 200)}")
    d = b["data"]["getPedidoConDetalles"]
    check(d and d["id"] == oid, "el pedido devuelto no es el solicitado")
    det = d.get("productos_detallados") or []
    check(any(p["id"] == pid and isinstance(p["stock"], int) for p in det), "faltan productos_detallados con stock")
    gl = gql(c, S["c1"], Q_LISTA, {"e": C1}).json()
    check("errors" not in gl and any(o["id"] == oid for o in gl["data"]["getPedidosCliente"]),
          "el pedido no figura en getPedidosCliente")
    return f"pedido {oid} con {len(det)} producto(s) detallado(s) desde Inventory; figura en la lista"


def t_p20(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p20"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    oid = r.json()["id"]
    for nombre, q, v in (("detalle", Q_DETALLE, {"id": oid, "e": C1}), ("lista", Q_LISTA, {"e": C1})):
        g = gql(c, S["c2"], q, v)
        b = g.json()
        check("errors" in b, f"({nombre}) sin errors en la respuesta")
        check("permiso" in json.dumps(b["errors"], ensure_ascii=False).lower(), f"({nombre}) el error no es de permisos")
        check(oid not in g.text, f"({nombre}) la respuesta revela el pedido ajeno")
    return "ambas consultas devuelven error de permisos sin datos del pedido ajeno"


def t_p21(c):
    objetivos = [
        ("inventory", "GET", f"{INVENTORY_DIRECT}/products", None),
        ("orders", "GET", f"{ORDERS_DIRECT}/orders/alguien@example.cl", None),
        ("clients", "GET", f"{CLIENTS_DIRECT}/clients/alguien@example.cl", None),
        ("payments", "POST", f"{PAYMENTS_DIRECT}/payments", {"order_id": "0" * 24, "monto": 1}),
        ("graphql", "POST", f"{GRAPHQL_DIRECT}/graphql", {"query": "{ getProductos { id } }"}),
        ("auth/introspect", "POST", f"{AUTH_DIRECT}/introspect", {"token": "x"}),
    ]
    for nombre, m, url, body in objetivos:
        a = c.call(m, url, body=body)
        b = c.call(m, url, body=body, headers={"X-Gateway-Secret": "secreto-incorrecto-e3"})
        check(a.status_code == 403, f"{nombre} sin secreto: HTTP {a.status_code} (esperado 403)")
        check(b.status_code == 403, f"{nombre} con secreto incorrecto: HTTP {b.status_code} (esperado 403)")
    return "los 6 servicios privados devuelven 403 sin secreto y con secreto incorrecto (12 solicitudes)"


def t_p22(c):
    body = {"nombre": "Cliente Uno E3", "email": C1, "password": "no-usar-e3"}
    r = c.call("POST", f"{GATEWAY}/api/clients", body=body)
    check(r.status_code == 201 or (r.status_code == 400 and "registrado" in r.text),
          f"creación HTTP {r.status_code}: {r.text[:120]}")
    p = c.call("GET", f"{GATEWAY}/api/clients/{C1}", token=S["c1"])
    check(p.status_code == 200, f"lectura propia HTTP {p.status_code}")
    check("password" not in p.json(), "la respuesta del perfil contiene password")
    a = c.call("GET", f"{GATEWAY}/api/clients/{C1}", token=S["c2"])
    check(a.status_code == 403, f"lectura ajena HTTP {a.status_code} (esperado 403)")
    return "perfil creado o preexistente; titular 200 sin password; cuenta ajena 403"


Q_PROFUNDA = "{ __schema { types { fields { type { ofType { ofType { ofType { name } } } } } } } }"


def t_p23(c):
    r = c.call("POST", f"{GATEWAY}/graphql", token=S["c1"], body={"query": Q_PROFUNDA})
    check(r.status_code in (200, 400), f"HTTP {r.status_code}")
    b = r.json()
    check("errors" in b, "la consulta profunda no devolvió errores (no hay límite activo)")
    check("profundidad" in json.dumps(b["errors"], ensure_ascii=False).lower(),
          f"el error no menciona la profundidad: {_short(b['errors'], 200)}")
    check(not b.get("data"), "la respuesta incluye datos pese al rechazo")
    return "consulta de profundidad 8 rechazada por el límite configurado; sin datos"


def t_p24(c):
    pid = S["pid"]
    r = nueva_orden(c, S["c1"], C1, pid, clave(c, "p24"))
    check(r.status_code == 200, f"preparación: pedido HTTP {r.status_code}")
    oid = r.json()["id"]
    rest = c.call("GET", f"{GATEWAY}/api/orders/{C1}", token=S["admin"])
    check(rest.status_code == 200, f"operador REST HTTP {rest.status_code} (esperado 200)")
    check(any(o["id"] == oid for o in rest.json()), "el operador no ve el pedido del cliente por REST")
    g = gql(c, S["admin"], Q_LISTA, {"e": C1}).json()
    check("errors" not in g, f"errores GraphQL del operador: {_short(g.get('errors'), 200)}")
    check(any(o["id"] == oid for o in g["data"]["getPedidosCliente"]), "el operador no ve el pedido por GraphQL")
    return f"el operador ve el pedido {oid} del cliente 1 por REST y GraphQL"


def t_p32(c):
    marca = f"{c.run}-{uuid.uuid4().hex[:8]}"
    cuerpo = {"nombre": "Visitante E3", "email": "visitante.e3@example.cl",
              "mensaje": f"Consulta de prueba {marca}: hacen tortas por encargo?"}
    ra = c.call("POST", f"{GATEWAY}/api/contact", body=cuerpo)
    check(ra.status_code == 201, f"(a) envío válido HTTP {ra.status_code}: {ra.text[:150]}")
    check(ra.json().get("id"), "(a) la respuesta no incluye el id del mensaje")
    rb = c.call("POST", f"{GATEWAY}/api/contact", body={"nombre": "A", "email": "no-es-correo", "mensaje": "corto"})
    check(rb.status_code in (400, 422), f"(b) datos inválidos HTTP {rb.status_code} (esperado 400 o 422)")
    rc = c.call("GET", f"{GATEWAY}/api/contact")
    check(rc.status_code == 401, f"(c) sin sesión HTTP {rc.status_code} (esperado 401)")
    rd = c.call("GET", f"{GATEWAY}/api/contact", token=S["c1"])
    check(rd.status_code == 403, f"(d) cliente HTTP {rd.status_code} (esperado 403)")
    check(marca not in rd.text, "(d) la respuesta 403 revela el contenido de los mensajes")
    re_ = c.call("GET", f"{GATEWAY}/api/contact", token=S["admin"])
    check(re_.status_code == 200, f"(e) operador HTTP {re_.status_code} (esperado 200)")
    check(any(marca in m.get("mensaje", "") for m in re_.json()), "(e) el operador no ve el mensaje enviado")
    return "(a) mensaje válido 201; (b) inválido rechazado; (c) sin sesión 401; (d) cliente 403 sin datos; (e) el operador lo lee"


def t_p33(c):
    email = f"registro.{c.run.lower()}.{uuid.uuid4().hex[:6]}.e3@example.cl"
    cuerpo = {"nombre": "Cuenta Registro E3", "email": email, "password": CLIENT_PASS}
    ra = c.call("POST", f"{GATEWAY}/api/register", body=cuerpo)
    check(ra.status_code == 201, f"(a) alta HTTP {ra.status_code}: {ra.text[:150]}")
    check(CLIENT_PASS not in ra.text, "(a) la respuesta contiene la contraseña")
    rl = c.call("POST", f"{GATEWAY}/api/login", body={"username": email, "password": CLIENT_PASS})
    check(rl.status_code == 200, f"(b) login HTTP {rl.status_code}")
    check(rl.json().get("rol") == "cliente", f"(b) rol {rl.json().get('rol')} (esperado cliente)")
    tok = rl.json()["access_token"]
    rp = c.call("GET", f"{GATEWAY}/api/clients/{email}", token=tok)
    check(rp.status_code == 200, f"(c) perfil propio HTTP {rp.status_code}")
    check(rp.json().get("email") == email and "password" not in rp.json(), "(c) perfil incorrecto o con password")
    rx = c.call("GET", f"{GATEWAY}/api/clients/{C1}", token=tok)
    check(rx.status_code == 403, f"(c) perfil ajeno HTTP {rx.status_code} (esperado 403)")
    rd = c.call("POST", f"{GATEWAY}/api/register", body=cuerpo)
    check(rd.status_code == 400, f"(d) alta repetida HTTP {rd.status_code} (esperado 400)")
    re_ = c.call("POST", f"{GATEWAY}/api/register", body={"nombre": "Intruso E3", "email": ADMIN_USER, "password": CLIENT_PASS})
    check(re_.status_code == 403, f"(e) correo del operador HTTP {re_.status_code} (esperado 403)")
    rf = c.call("POST", f"{GATEWAY}/api/register", body={"nombre": "Corta E3", "email": f"corta.{uuid.uuid4().hex[:6]}.e3@example.cl", "password": "123"})
    check(rf.status_code == 400, f"(f) contraseña corta HTTP {rf.status_code} (esperado 400)")
    return "(a) alta 201; (b) login con rol cliente; (c) perfil propio 200 y ajeno 403; (d) repetida 400; (e) correo reservado 403; (f) clave corta 400"


# --------------------------------------------------------------------------------------
# Ejecución
# --------------------------------------------------------------------------------------
def sh(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if out.returncode != 0 or not out.stdout.strip():
            return "n/d"
        return out.stdout.strip().splitlines()[0]
    except Exception:
        return "n/d"


def _git_estado():
    if sh(["git", "rev-parse", "--short", "HEAD"]) == "n/d":
        return "sin repositorio Git"
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, timeout=10)
        return "con cambios sin commitear" if out.stdout.strip() else "limpio"
    except Exception:
        return "n/d"


def entorno_info():
    paquetes = {}
    for p in ("fastapi", "uvicorn", "motor", "pymongo", "httpx", "pydantic"):
        try:
            paquetes[p] = im.version(p)
        except im.PackageNotFoundError:
            paquetes[p] = "no instalado en este entorno"
    return {"sistema": platform.platform(), "python": platform.python_version(), "paquetes": paquetes,
            "node": sh(["node", "--version"]), "mongo": sh(["mongod", "--version"]),
            "commit": sh(["git", "rev-parse", "--short", "HEAD"]),
            "git_estado": _git_estado(),
            "host": platform.node(), "ejecutor": os.getenv("E3_EJECUTOR", os.getenv("USER", "n/d"))}


def preparar():
    """Preparación común (no es una prueba): cuentas, tokens, producto de referencia, instantánea."""
    c = Ctx("SETUP", "prep")
    try:
        for u in (C1, C2):
            c.call("POST", f"{AUTH_DIRECT}/register", body={"username": u, "password": CLIENT_PASS})  # 400 si ya existe
        S["admin"] = login(c, ADMIN_USER, ADMIN_PASS)
        S["c1"] = login(c, C1, CLIENT_PASS)
        S["c2"] = login(c, C2, CLIENT_PASS)
        cat = catalogo(c)
        check(cat, "el catálogo está vacío: cargue el seed")
        S["catalogo"] = {p["id"]: dict(p) for p in cat}
        candidatos = [p for p in cat if p["stock"] >= 10 and not p["nombre"].startswith("__E3")]
        check(candidatos, "ningún producto tiene stock >= 10; reponga el seed")
        S["pid"] = max(candidatos, key=lambda p: p["stock"])["id"]
    finally:
        c.close()


def restaurar():
    """Devuelve cada producto a su estado inicial y elimina temporales."""
    c = Ctx("SETUP", "rest")
    log = []
    try:
        for p in catalogo(c):
            if p["nombre"].startswith("__E3"):
                c.call("DELETE", f"{GATEWAY}/api/products/{p['id']}", token=S["admin"])
                log.append(f"eliminado temporal {p['id']}")
        for pid, p in S["catalogo"].items():
            body = {"nombre": p["nombre"], "precio": p["precio"], "img": p["img"], "stock": p["stock"]}
            r = c.call("PUT", f"{GATEWAY}/api/products/{pid}", token=S["admin"], body=body)
            log.append(f"{p['nombre']}: stock restaurado a {p['stock']} (HTTP {r.status_code})")
    finally:
        c.close()
    return log


def ejecutar(run):
    if httpx is None:
        sys.exit("Falta httpx: active el venv del Backend (source Backend/venv/bin/activate).")
    if not ADMIN_PASS or not CLIENT_PASS:
        sys.exit("Defina E3_ADMIN_PASS y E3_CLIENT_PASS (variables de entorno; no se guardan en evidencias).")
    rd = EVID / f"RUN_{run}"
    if rd.exists():
        sys.exit(f"{rd} ya existe: las ejecuciones no se sobrescriben. Use otra etiqueta.")
    rd.mkdir(parents=True)
    env = entorno_info()
    inicio = ahora()
    print(f"== RUN {run} | {inicio} | commit {env['commit']} ==")
    try:
        preparar()
    except (AssertionError, Blocked) as e:
        rd.rmdir() if not any(rd.iterdir()) else None
        sys.exit(f"Preparación fallida: {e}")
    resultados, consola = {}, []
    try:
        for t in TESTS:
            if t["tipo"] != "auto":
                continue
            c = Ctx(run, t["id"])
            try:
                obs, estado = globals()[t["fn"]](c), "aprobada"
            except AssertionError as e:
                obs, estado = str(e), "fallida"
            except Blocked as e:
                obs, estado = str(e), "bloqueada"
            except NotExecuted as e:
                obs, estado = str(e), "no_ejecutada"
            except Exception as e:  # error inesperado = fallo observado, no se oculta
                obs, estado = f"{type(e).__name__}: {e}", "fallida"
            finally:
                c.close()
            fin_prueba = ahora()
            (rd / f"{t['id']}.json").write_text(json.dumps(
                {"run": run, "prueba": t["id"], "nombre": t["nombre"], "criterio": t["ca_id"], "esperado": t["esp"],
                 "observado": obs, "estado": estado, "hora": fin_prueba, "solicitudes": c.calls},
                ensure_ascii=False, indent=2), encoding="utf-8")
            resultados[t["id"]] = {"estado": estado, "observado": obs, "evidencia": f"evidencias/RUN_{run}/{t['id']}.json",
                                   "solicitudes": len(c.calls), "hora": fin_prueba}
            linea = f"{t['id']} {ESTADO_TXT[estado]:<13} {t['nombre']} -> {obs}"
            consola.append(linea)
            print(linea)
    finally:
        restauracion = restaurar()
    fin = ahora()
    resumen = {"run": run, "inicio": inicio, "fin": fin, "protocolo": PROTOCOLO_VERSION, "restauracion": restauracion,
               "tests": resultados, **env}
    (rd / "resultados.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8")
    (rd / "consola.txt").write_text("\n".join(consola + ["", *restauracion]) + "\n", encoding="utf-8")
    generar_informe()
    cuenta = {e: sum(1 for r in resultados.values() if r["estado"] == e) for e in ESTADOS}
    print(f"== RUN {run} terminado: {cuenta} | informe en {INFORME} ==")


# --------------------------------------------------------------------------------------
# Informe LaTeX
# --------------------------------------------------------------------------------------
def tx(s):
    s = "" if s is None else str(s)
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_\allowbreak{}", "/": r"/\allowbreak{}", "{": r"\{",
           "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}", "→": "->", "≥": ">=", "—": "---",
           "–": "--", "“": "``", "”": "''", "’": "'"}
    return "".join(rep.get(ch, ch) for ch in s)


def estado_tex(e):
    color = {"aprobada": "green!45!black", "fallida": "red!75!black", "bloqueada": "orange!85!black",
             "no_ejecutada": "gray"}[e]
    return rf"\textcolor{{{color}}}{{\textbf{{{ESTADO_TXT[e]}}}}}"


def lt(pesos, cabecera, filas, ancho=17.0, size=r"\footnotesize"):
    n = len(pesos)
    util = ancho - 0.42 * n
    tot = sum(pesos)
    cols = "|".join(rf">{{\raggedright\arraybackslash}}p{{{util * p / tot:.2f}cm}}" for p in pesos)
    out = [size, rf"\begin{{longtable}}{{|{cols}|}}", r"\hline",
           " & ".join(rf"\textbf{{{tx(h)}}}" for h in cabecera) + r" \\ \hline", r"\endhead"]
    for f in filas:
        out.append(" & ".join(f) + r" \\ \hline")
    out.append(r"\end{longtable}")
    out.append(r"\normalsize")
    return "\n".join(out) + "\n"


def cargar_runs():
    runs = {}
    for d in sorted(EVID.glob("RUN_*")):
        f = d / "resultados.json"
        if f.exists():
            runs[d.name[4:]] = json.loads(f.read_text(encoding="utf-8"))
    return runs


def cargar_manuales(runs=None):
    """Pruebas manuales: una sola ejecución por prueba (una fila por ID en evidencias/manuales.csv)."""
    cab = ["id", "estado", "observado", "evidencia", "navegador", "viewport", "ejecutor", "fecha"]
    datos = {}
    if MANUAL_CSV.exists():
        with MANUAL_CSV.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("id"):
                    est = (row.get("estado") or "no_ejecutada").strip()
                    row["estado"] = est if est in ESTADOS else "no_ejecutada"
                    datos[row["id"].strip()] = row
    faltan = [t["id"] for t in TESTS if t["tipo"] == "manual" and t["id"] not in datos]
    if faltan and runs:  # plantilla editable
        EVID.mkdir(parents=True, exist_ok=True)
        nuevo = not MANUAL_CSV.exists()
        with MANUAL_CSV.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if nuevo:
                w.writerow(cab)
            for tid in faltan:
                w.writerow([tid, "no_ejecutada", "", "", "", "", "", ""])
                datos[tid] = dict(zip(cab, [tid, "no_ejecutada", "", "", "", "", "", ""]))
    return datos


def resultado(tid, run, runs, manual):
    """-> (estado, observado, evidencia, extra)"""
    t = META[tid]
    if t["tipo"] == "auto":
        r = runs[run]["tests"].get(tid)
        if not r:
            return "no_ejecutada", "sin registro en esta ejecución", "", {}
        return r["estado"], r["observado"], f"E-{run}-{tid}", {"hora": r.get("hora", "")}
    m = manual.get(tid)
    if not m:
        return "no_ejecutada", "sin registro manual", "", {}
    return m["estado"], m.get("observado", ""), m.get("evidencia", ""), m


def consolidar(estados):
    for e in ("fallida", "bloqueada", "no_ejecutada"):
        if e in estados:
            return e
    return "aprobada" if estados else "no_ejecutada"


def escribir(nombre, contenido):
    INFORME.mkdir(parents=True, exist_ok=True)
    (INFORME / nombre).write_text(contenido, encoding="utf-8")


def generar_informe():
    runs = cargar_runs()
    manual = cargar_manuales(runs)
    # --- tablas independientes de las ejecuciones ---
    escribir("requisitos.tex", lt([0.7, 3.2, 5], ["ID", "Requisito", "Afirmación a sustentar"],
             [[tx(k), tx(v["n"]), tx(v["afirm"])] for k, v in REQS.items()]))
    filas = []
    for k, f in FLUJOS.items():
        cas = ", ".join(t["ca_id"] for t in TESTS if t["flujo"] == k) or "sin criterio"
        filas.append([tx(k), tx(f["n"]), tx(f["req"]), tx(f["rol"]), tx(f["pantalla"]), tx(f["serv"])])
    escribir("inventario_a.tex", lt([0.6, 2.2, 1.0, 1.6, 2.6, 3.0],
             ["ID", "Flujo", "Req.", "Rol", "Pantalla", "Servicios y protocolo"], filas))
    filas = []
    for k, f in FLUJOS.items():
        cas = ", ".join(t["ca_id"] for t in TESTS if t["flujo"] == k) or "sin criterio"
        filas.append([tx(k), tx(f["datos"]), tx(f["crit"]), tx(f["ext"]), tx(f["ini"]), tx(cas)])
    escribir("inventario_b.tex", lt([0.6, 2.0, 1.25, 2.2, 2.2, 2.0],
             ["ID", "Datos afectados", "Criticidad", "Dependencia externa (tipo)", "Estado inicial", "Criterios asociados"], filas))
    fichas = []
    for t in TESTS:
        fil = [("Identificación", f"{t['id']} --- {t['nombre']} | Flujo {t['flujo']} | Requisitos {', '.join(t['req'])} | {t['ca_id']} | Tipo: {t['tipo']}"),
               ("Criterio de aceptación", f"{t['ca_id']}: {t['ca']}"),
               ("Precondiciones", t["pre"] + " Versión y entorno: ver ficha del entorno; datos: seed ficticio."),
               ("Procedimiento", t["proc"]),
               ("Resultado esperado", t["esp"]),
               ("Verificación", t["ver"]),
               ("Restauración", "Al terminar la ejecución se restaura el stock original de los productos (PUT como operador) y se eliminan los productos temporales; los pedidos, mensajes de contacto y cuentas de prueba permanecen.")]
        fichas.append(rf"\noindent\textbf{{{tx(t['id'])} --- {tx(t['nombre'])}}}\par\vspace{{2pt}}")
        fichas.append(r"{\footnotesize\begin{tabularx}{\textwidth}{|>{\bfseries}p{3.0cm}|X|}\hline")
        for k, v in fil:
            fichas.append(f"{tx(k)} & {tx(v)} \\\\ \\hline")
        fichas.append(r"\end{tabularx}}\par\vspace{8pt}")
    escribir("fichas_pruebas.tex", "\n".join(fichas) + "\n")
    if not runs:
        for n in ("ejecuciones", "resultados_todas", "comparacion", "indicadores", "trazabilidad", "conclusiones",
                  "indice_evidencias", "manuales_resultados"):
            escribir(n + ".tex", r"\pendiente{Aún no hay ejecuciones: ejecute \texttt{python pruebas\_e3.py --run A}}" + "\n")
        return
    etiquetas = sorted(runs)
    final = etiquetas[-1]
    commit_final = runs[final].get("commit")
    consideradas = [r for r in etiquetas if runs[r].get("commit") == commit_final]
    # --- ejecuciones ---
    filas = []
    for r in etiquetas:
        d = runs[r]
        filas.append([tx(f"RUN-{r}"), tx(d["inicio"]), tx(d["fin"]), tx(d["ejecutor"]), tx(d["host"]),
                      tx(f"{d['commit']} ({d.get('git_estado', '')})"), tx("sí" if r in consideradas else "no (otra versión)")])
    escribir("ejecuciones.tex", lt([1.5, 2.4, 2.4, 1.4, 1.4, 2.2, 1.8],
             ["Ejecución", "Inicio", "Fin", "Ejecutor", "Equipo", "Commit", "En indicadores"], filas))
    # --- resultados por ejecución (automáticas + manuales) ---
    bloques = []
    for r in etiquetas:
        filas = []
        for t in TESTS:
            if t["tipo"] != "auto":
                continue
            e, obs, ev, _ = resultado(t["id"], r, runs, manual)
            filas.append([tx(t["id"]), tx(t["nombre"]), estado_tex(e), tx(obs), tx(ev)])
        bloques.append(rf"\subsubsection*{{Ejecución RUN-{tx(r)} (commit {tx(runs[r]['commit'])})}}")
        bloques.append(lt([0.9, 2.5, 1.3, 5.4, 1.4], ["Prueba", "Nombre", "Estado", "Resultado observado", "Evidencia"], filas))
    escribir("resultados_todas.tex", "\n".join(bloques))
    # --- comparación entre ejecuciones ---
    filas = []
    intermitentes = []
    for t in TESTS:
        if t["tipo"] != "auto":
            continue
        ests = [resultado(t["id"], r, runs, manual)[0] for r in etiquetas]
        estable = "Estable" if len(set(ests)) == 1 else "INTERMITENTE"
        if estable != "Estable":
            intermitentes.append(t["id"])
        filas.append([tx(t["id"]), tx(t["nombre"])] + [estado_tex(e) for e in ests] + [tx(estable)])
    escribir("comparacion.tex", lt([0.9, 3.0] + [1.3] * len(etiquetas) + [1.4],
             ["Prueba", "Nombre"] + [f"RUN-{r}" for r in etiquetas] + ["Consistencia"], filas))
    # --- consolidado (versión final) ---
    cons = {}
    for t in TESTS:
        ests = [resultado(t["id"], r, runs, manual)[0] for r in consideradas]
        cons[t["id"]] = consolidar(ests)
    n = len(TESTS)
    cnt = {e: sum(1 for v in cons.values() if v == e) for e in ESTADOS}
    ejecutadas = cnt["aprobada"] + cnt["fallida"]
    req_con_prueba = {r for t in TESTS for r in t["req"]}
    demostrados = [r for r in REQS if any(r in t["req"] for t in TESTS)
                   and all(cons[t["id"]] == "aprobada" for t in TESTS if r in t["req"])]

    def pct(a, b):
        return f"{100 * a / b:.1f}\\%" if b else "no calculable (denominador cero)"

    ind = [
        ["Cobertura del diseño", f"{len(req_con_prueba)} / {len(REQS)}", pct(len(req_con_prueba), len(REQS)),
         "Requisitos con criterio y prueba definidos. Mide planificación, no logro."],
        ["Ejecución del plan", f"{ejecutadas} / {n}", pct(ejecutadas, n),
         f"Pruebas distintas aprobadas o fallidas. Bloqueadas: {cnt['bloqueada']}; no ejecutadas: {cnt['no_ejecutada']}."],
        ["Aprobación observada", f"{cnt['aprobada']} / {ejecutadas}", pct(cnt["aprobada"], ejecutadas),
         "Pruebas distintas aprobadas / pruebas distintas ejecutadas."],
        ["Logro demostrado", f"{len(demostrados)} / {len(REQS)}", pct(len(demostrados), len(REQS)),
         "Requisitos cuyas pruebas aprobaron todas. Un requisito parcial no cuenta."],
    ]
    txt = [r"\noindent Versión evaluada: commit \texttt{" + tx(commit_final) + r"}. Ejecuciones consideradas: "
           + tx(", ".join(f"RUN-{r}" for r in consideradas)) + ".\n",
           r"\noindent\textbf{Criterio de consolidación (definido antes de resumir):} una prueba distinta cuenta como "
           r"aprobada solo si fue aprobada en todas las ejecuciones de la versión final; si alguna falló cuenta como fallida; "
           r"si ninguna falló pero alguna quedó bloqueada o no ejecutada, cuenta como tal. Las ejecuciones de otra versión no se suman.\par\medskip"]
    txt.append(lt([2.2, 1.6, 1.6, 6.0], ["Indicador", "Cociente", "Porcentaje", "Definición y cuidado de interpretación"],
                  [[tx(a), tx(b), c_, tx(d)] for a, b, c_, d in ind]))
    txt.append(r"\noindent\textbf{Conteos de pruebas distintas (plan = " + str(n) + r"):} aprobadas " + str(cnt["aprobada"])
               + ", fallidas " + str(cnt["fallida"]) + ", bloqueadas " + str(cnt["bloqueada"]) + ", no ejecutadas "
               + str(cnt["no_ejecutada"]) + r". Pruebas intermitentes entre ejecuciones: "
               + (tx(", ".join(intermitentes)) if intermitentes else "ninguna") + r".\par")
    txt.append(r"\noindent\textbf{Requisitos demostrados en el entorno evaluado:} "
               + (tx(", ".join(demostrados)) if demostrados else "ninguno") + r".\par")
    txt.append(r"\noindent\textbf{Estos porcentajes no equivalen a probabilidad de éxito en producción.}")
    escribir("indicadores.tex", "\n".join(txt) + "\n")
    # --- trazabilidad (una fila por prueba) ---
    def concl_req(r):
        ts = [t for t in TESTS if r in t["req"]]
        if not ts:
            return "No demostrada"
        ok = sum(1 for t in ts if cons[t["id"]] == "aprobada")
        return "Demostrada en el entorno evaluado" if ok == len(ts) else ("Parcialmente demostrada" if ok else "No demostrada")
    filas = []
    for t in TESTS:
        f = FLUJOS[t["flujo"]]
        evs, runs_txt = [], []
        if t["tipo"] == "manual":
            runs_txt = ["Manual (una ejecución)"]
            ev = resultado(t["id"], final, runs, manual)[2]
            evs = [ev] if ev else []
        else:
            for r in consideradas:
                e, _, ev, _ = resultado(t["id"], r, runs, manual)
                runs_txt.append(f"RUN-{r}")
                if ev:
                    evs.append(ev)
        filas.append([tx(", ".join(t["req"])), tx(t["flujo"]), tx(f["pantalla"]), tx(f["rol"]), tx(f["serv"]), tx(t["ca_id"]),
                      tx(t["id"]), tx(", ".join(runs_txt)), tx(", ".join(evs) or "—"), estado_tex(cons[t["id"]]),
                      tx("; ".join(sorted({concl_req(r) for r in t["req"]})))])
    escribir("trazabilidad.tex", lt([0.8, 0.6, 1.85, 1.2, 1.9, 0.95, 0.9, 1.2, 2.2, 1.1, 1.6],
             ["Req.", "Flujo", "Pantalla", "Rol", "Servicio / integración", "Criterio", "Prueba", "Ejecución", "Evidencia",
              "Resultado", "Conclusión"], filas, ancho=25.0, size=r"\scriptsize"))
    # --- matriz de conclusiones ---
    filas = []
    for r, v in REQS.items():
        ts = [t["id"] for t in TESTS if r in t["req"]]
        filas.append([tx(f"{r}: {v['n']}"), tx(v["afirm"]), tx(", ".join(ts) or "—"),
                      tx(concl_req(r)), tx(v["lim"]), tx(v["riesgo"]), tx(v["acc"])])
    escribir("conclusiones.tex", lt([2.0, 2.6, 1.0, 1.6, 2.6, 2.0, 2.4],
             ["Requisito", "Afirmación", "Pruebas", "Resultado", "Límite de validez", "Riesgo pendiente", "Próxima acción"],
             filas, ancho=25.0, size=r"\scriptsize"))
    # --- índice de evidencias ---
    filas = []
    for r in etiquetas:
        for t in TESTS:
            if t["tipo"] == "auto" and t["id"] in runs[r]["tests"]:
                x = runs[r]["tests"][t["id"]]
                filas.append([tx(f"E-{r}-{t['id']}"), tx(f"RUN-{r}"), tx(t["id"]), tx(x["evidencia"]),
                              tx(f"{x['solicitudes']} solicitud(es) depurada(s)")])
        filas.append([tx(f"E-{r}-consola"), tx(f"RUN-{r}"), tx("todas"), tx(f"evidencias/RUN_{r}/consola.txt"),
                      tx("salida de la suite y registro de restauración")])
    for tid, m in sorted(manual.items()):
        archivos = [a.strip() for a in (m.get("evidencia") or "").split(";") if a.strip()]
        for n, a in enumerate(archivos, 1):
            filas.append([tx(f"E-M-{tid}-{n}"), tx("Manual"), tx(tid), tx(f"evidencias/capturas/{a}"),
                          tx("captura de pantalla (prueba manual)")])
    escribir("indice_evidencias.tex", lt([1.5, 1.25, 0.9, 4.6, 2.45], ["ID", "Ejecución", "Prueba", "Ubicación", "Contenido"], filas))
    # --- resultados manuales detallados ---
    filas = []
    for tid, m in sorted(manual.items()):
        cond = "; ".join(x for x in (m.get("navegador", ""), m.get("viewport", ""), m.get("ejecutor", ""), m.get("fecha", "")) if x)
        filas.append([tx(tid), tx(META[tid]["nombre"]), estado_tex(m["estado"]), tx(m.get("observado", "")), tx(cond)])
    escribir("manuales_resultados.tex", lt([1.2, 2.3, 1.7, 6.4, 3.0],
             ["Prueba", "Nombre", "Estado", "Observado", "Navegador; viewport; ejecutor; fecha y hora"], filas))
    # --- entorno de la ejecución final ---
    d = runs[final]
    pk = ", ".join(f"{k} {v}" for k, v in d["paquetes"].items())
    ent = [r"\begin{tabularx}{\textwidth}{|>{\bfseries}p{3.4cm}|X|}\hline"]
    for k, v in (("Ejecución final", f"RUN-{final}"), ("Sistema", d["sistema"]), ("Python", d["python"]),
                 ("Paquetes (venv)", pk), ("Node.js", d["node"]), ("MongoDB", d["mongo"]),
                 ("Commit", f"{d['commit']} ({d.get('git_estado', '')})"), ("Equipo / ejecutor", f"{d['host']} / {d['ejecutor']}"),
                 ("Protocolo", f"versión {d['protocolo']}")):
        ent.append(f"{tx(k)} & {tx(v)} \\\\ \\hline")
    ent.append(r"\end{tabularx}")
    escribir("entorno.tex", "\n".join(ent) + "\n")
    # --- bitácora git (si existe repositorio) ---
    try:
        out = subprocess.run(["git", "log", "-n", "80", "--date=iso", "--pretty=format:%h|%ad|%an|%s"],
                             capture_output=True, text=True, timeout=15)
        lineas = [l.split("|", 3) for l in out.stdout.splitlines() if l.count("|") >= 3]
    except Exception:
        lineas = []
    if lineas:
        escribir("bitacora_git.tex", lt([1.2, 2.6, 2.0, 6.8], ["Commit", "Fecha", "Autor", "Mensaje"],
                 [[tx(x) for x in l] for l in lineas]))
    else:
        escribir("bitacora_git.tex", r"\pendiente{No se encontró un repositorio Git en esta carpeta; adjunte el historial de cambios o ejecute la suite dentro del repositorio.}" + "\n")


def main():
    ap = argparse.ArgumentParser(description="Suite de validación E3 - Dulce Hogar")
    ap.add_argument("--run", metavar="ETIQUETA", help="ejecuta la suite y guarda evidencias en evidencias/RUN_<etiqueta>")
    ap.add_argument("--informe", action="store_true", help="regenera las tablas LaTeX desde las evidencias existentes")
    a = ap.parse_args()
    if a.run:
        ejecutar(a.run)
    elif a.informe:
        generar_informe()
        print(f"Tablas regeneradas en {INFORME}")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
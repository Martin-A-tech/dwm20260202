# ADR-001: REST frente a gRPC y analítica entre microservicios

- **Estado:** aceptado
- **Fecha:** 2026-12-04
- **Revisado:** 2026-12-08, tras los incrementos I7–I9 (contacto, registro unificado y administración). La decisión no cambia; ver §8.
- **Reemplaza:** la versión de la Evaluación 2, cuya comparación de latencias no era comparable (ver §4).

## 1. Contexto
Dulce Hogar es una panadería con venta en línea. El caso proyecta **500 pedidos diarios**, con atención de lunes a sábado de 07:00 a 20:00 (13 horas).

Los servicios (Inventory, Orders, Clients, Payments, Auth y GraphQL Gateway) se comunican hoy por **REST/JSON**, y el navegador solo conoce el API Gateway. Desde la versión `c65131b`, el gateway también compone dos operaciones nuevas, ambas por REST:
- el **alta de cuenta** (`POST /api/register`, que llama a Auth y a Clients);
- el **mensaje de contacto** (`POST /api/contact` y `GET /api/contact`, que llaman a Clients).

La Evaluación 2 pidió justificar la aplicabilidad de gRPC y de un servicio de analítica con la demanda caracterizada y con alternativas.

## 2. Caracterización de la demanda (proyección, no medición)
Estos son supuestos explícitos, que deben revisarse con datos reales del negocio:

| Supuesto | Valor |
|---|---|
| Pedidos por día | 500 (dato del caso) |
| Horas de atención | 13 |
| Solicitudes HTTP por pedido (navegar, autenticar, crear pedido, pagar, consultar) | 15 (supuesto) |
| Factor de punta sobre el promedio | 5x (supuesto) |

Resultado: 500 × 15 = 7 500 solicitudes al día, lo que equivale a unas 0,16 solicitudes/s en promedio y unas 0,8 solicitudes/s en punta.

El registro de cuentas y los mensajes de contacto son operaciones ocasionales, de unas pocas por pedido como máximo. No cambian el orden de magnitud: la punta sigue por debajo de 1 solicitud/s.

Los mensajes son JSON de pedidos, catálogo, perfiles y contacto, de pocos kilobytes (con 8 productos de prueba). Los requisitos no incluyen streaming, reportes intensivos ni procesamiento por lotes.

## 3. Objetivos y escenarios
- Atender la carga proyectada sin una degradación perceptible para el usuario.
- Mantener bajo el costo de despliegue, de integración con el frontend (el navegador, sin adaptadores) y de mantenimiento por un equipo pequeño.

Escenarios considerados:
- (a) compra con reserva de stock (Orders → Inventory);
- (b) compensación de stock tras un pago rechazado (Payments → Inventory);
- (c) consulta agregada de un pedido (GraphQL → Orders + Inventory);
- (d) reporte diario de ventas;
- (e) alta de cuenta compuesta por el gateway (Auth → Clients);
- (f) registro y lectura de mensajes de contacto (gateway → Clients).

## 4. Alternativas
| Alternativa | Ventajas | Desventajas para este caso |
|---|---|---|
| **REST/JSON (elegida)** | Ya implementada; el navegador y GraphQL la consumen directamente; depuración simple. | Sin contrato tipado estricto; sin streaming. |
| gRPC unario entre servicios | Contratos tipados (`.proto`), mensajes compactos y deadlines nativos. | Requiere un adaptador para el navegador, generación de código, TLS/mTLS y herramientas adicionales. A 0,8 solicitudes/s el beneficio no se notaría. |
| gRPC con streaming | Permite eventos y flujos continuos. | El caso no tiene flujos de eventos. |
| Servicio de analítica separado | Aísla las cargas pesadas de lectura. | El reporte diario de 500 pedidos se resuelve con una consulta sobre la base de Orders, así que no justifica un subsistema aparte. |

**Sobre la evidencia de la Evaluación 2:** los ensayos de catálogo reportaron un p95 de 478,09 ms con REST (5 usuarios) y de 1 307,76 ms con gRPC (20 usuarios). Esos números **no son comparables**, porque se midieron con concurrencias distintas, y el ensayo de catálogo no medía directamente la operación gRPC. Por eso **no se usan para afirmar que REST sea más rápido**: la decisión se apoya en la demanda proyectada y en la complejidad.

## 5. Decisión
Se mantiene **REST/JSON** entre servicios. En esta versión **no se implementa gRPC** ni un **servicio de analítica**.

## 6. Consecuencias
- Menor complejidad de despliegue y de integración con el frontend.
- No hay contrato tipado entre servicios. Los contratos se verifican con las pruebas de integración de la suite `pruebas_e3.py`; las operaciones nuevas, con P32 (contacto) y P33 (alta de cuenta).
- Las operaciones compuestas por el gateway son **llamadas REST secuenciales, sin transacción distribuida**. En el alta de cuenta, si Auth crea la credencial y Clients no responde, el gateway devuelve 502 y la cuenta queda sin perfil. Ese caso no se probó; el criterio de P33 cubre el camino exitoso y los rechazos de validación. gRPC tampoco lo resolvería: haría falta compensación o un reintento idempotente del perfil.
- El expediente de la Evaluación 3 **no emite conclusiones de rendimiento**; solo valida la corrección funcional y de seguridad en el entorno local.

## 7. Criterios para revisar esta decisión
El ADR se reabre si se cumple alguna de estas condiciones:
1. la carga real supera la proyección en un orden de magnitud;
2. aparece un flujo de eventos o de streaming (por ejemplo, seguimiento de despacho);
3. se requiere un reporte intensivo sobre grandes volúmenes;
4. se mide que la latencia de una llamada interna compromete un objetivo declarado.

En ese caso, antes de decidir hay que medir ambas alternativas con la misma carga y la misma concurrencia.

## 8. Revisión del 2026-12-08
Los incrementos I7–I9 (pantalla de administración, contacto con backend y alta de cuenta unificada) agregaron dos operaciones compuestas por el gateway y una pantalla nueva. Las tres usan REST/JSON y no activan ninguno de los criterios de §7: no agregan carga significativa, streaming ni reportes. **La decisión se mantiene.** La única consecuencia nueva es la composición sin transacción del alta de cuenta (§6).
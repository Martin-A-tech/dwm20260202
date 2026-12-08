# ADR-001: REST frente a gRPC y analítica entre microservicios

- **Estado:** aceptado
- **Fecha:** 2026-12-04
- **Reemplaza:** versión de la Evaluación 2, cuya comparación de latencias no era comparable (ver §4)

## 1. Contexto
Dulce Hogar es una panadería con venta en línea. El caso proyecta **500 pedidos diarios**, con atención de lunes a sábado de 07:00 a 20:00 (13 horas).
Los servicios (Inventory, Orders, Clients, Payments, Auth y GraphQL Gateway) se comunican hoy por **REST/JSON**; el navegador solo conoce el API Gateway.
La Evaluación 2 pidió justificar la aplicabilidad de gRPC y de un servicio de analítica con demanda caracterizada y alternativas.

## 2. Caracterización de la demanda (proyección, no medición)
Supuestos explícitos (a revisar con datos reales del negocio):

| Supuesto | Valor |
|---|---|
| Pedidos por día | 500 (dato del caso) |
| Horas de atención | 13 |
| Solicitudes HTTP por pedido (navegar, autenticar, crear pedido, pagar, consultar) | 15 (supuesto) |
| Factor de punta sobre el promedio | 5x (supuesto) |

Resultado: 500 × 15 = 7 500 solicitudes/día ≈ 0,16 solicitudes/s en promedio y ≈ 0,8 solicitudes/s en punta.
Tamaño de mensajes: JSON de pedidos y catálogo de pocos kilobytes (8 productos de prueba). No hay streaming, ni reportes intensivos, ni procesamiento por lotes en los requisitos.

## 3. Objetivos y escenarios
- Atender la carga proyectada sin degradación perceptible para el usuario.
- Mantener bajo el costo de despliegue, de integración con el frontend (navegador, sin adaptadores) y de mantenimiento por un equipo pequeño.
- Escenarios considerados: (a) compra con reserva de stock (Orders → Inventory); (b) compensación de stock tras un pago rechazado (Payments → Inventory); (c) consulta agregada de un pedido (GraphQL → Orders + Inventory); (d) reporte diario de ventas.

## 4. Alternativas
| Alternativa | Ventajas | Desventajas para este caso |
|---|---|---|
| **REST/JSON (elegida)** | Ya implementada; consumible directamente por el navegador y por GraphQL; depuración simple | Sin contrato tipado estricto; sin streaming |
| gRPC unario entre servicios | Contratos tipados (`.proto`), mensajes compactos, deadlines nativos | Requiere adaptador para el navegador, generación de código, TLS/mTLS y herramientas adicionales; beneficio no visible a 0,8 solicitudes/s |
| gRPC con streaming | Eventos y flujos continuos | No hay flujo de eventos en el caso |
| Servicio de analítica separado | Aísla cargas pesadas de lectura | El reporte diario de 500 pedidos se resuelve con una consulta sobre la base de Orders; no se justifica un subsistema |

**Sobre la evidencia de la Evaluación 2:** los ensayos de catálogo reportaron p95 de 478,09 ms (REST, 5 usuarios) y 1 307,76 ms (gRPC, 20 usuarios).
Esos números **no son comparables** (concurrencias distintas) y el ensayo de catálogo no medía directamente la operación gRPC.
Por eso **no se usan para afirmar que REST sea más rápido**; la decisión se apoya en la demanda proyectada y en la complejidad.

## 5. Decisión
Mantener **REST/JSON** entre servicios. **No implementar gRPC** ni un **servicio de analítica** en esta versión.

## 6. Consecuencias
- Menor complejidad de despliegue y de integración con el frontend.
- Sin contrato tipado entre servicios: los contratos se verifican con las pruebas de integración (suite `pruebas_e3.py`).
- El expediente de la Evaluación 3 **no emite conclusiones de rendimiento**; solo valida corrección funcional y de seguridad en el entorno local.

## 7. Criterios para revisar esta decisión
Reabrir el ADR si: (i) la carga real supera en un orden de magnitud la proyección; (ii) aparece un flujo de eventos o streaming (p. ej., seguimiento de despacho);
(iii) se requiere un reporte intensivo sobre grandes volúmenes; o (iv) se mide que la latencia de una llamada interna compromete un objetivo declarado.
En ese caso, medir con la misma carga y concurrencia para ambas alternativas antes de decidir.
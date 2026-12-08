import contextlib
import os
import secrets
import httpx
from fastapi import FastAPI, HTTPException, Header, Depends
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
from bson import ObjectId

MONGO_URI = "mongodb://localhost:27017"
DB_NAME = "dulce_hogar_payments"
ORDERS_URL = "http://127.0.0.1:9400"
INVENTORY_URL = "http://127.0.0.1:9200"

client = None
db = None
collection = None

INTERNAL_GATEWAY_SECRET = os.getenv("INTERNAL_GATEWAY_SECRET")
if not INTERNAL_GATEWAY_SECRET:
    raise RuntimeError("INTERNAL_GATEWAY_SECRET no está configurado")

SERVICE_HEADERS = {"X-Gateway-Secret": INTERNAL_GATEWAY_SECRET}


async def verify_gateway(x_gateway_secret: str = Header(None)):
    if not x_gateway_secret or not secrets.compare_digest(x_gateway_secret, INTERNAL_GATEWAY_SECRET):
        raise HTTPException(status_code=403, detail="Solicitud no autorizada")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global client, db, collection
    client = AsyncIOMotorClient(MONGO_URI)
    db = client[DB_NAME]
    collection = db["payments"]
    yield
    client.close()


app = FastAPI(title="Payments Service - Dulce Hogar", lifespan=lifespan)


class PaymentIn(BaseModel):
    order_id: str
    monto: int
    tarjeta: str = "1234"  # pasarela simulada: la tarjeta que termina en "0000" es rechazada


class PaymentOut(BaseModel):
    id: str
    order_id: str
    monto: int
    estado: str


async def _marcar_pedido(http: httpx.AsyncClient, order_id: str, estado: str) -> bool:
    """Actualiza el estado del pedido en Orders. Devuelve True solo si Orders confirma (HTTP 200)."""
    try:
        res = await http.patch(
            f"{ORDERS_URL}/orders/{order_id}/estado",
            json={"estado": estado},
            headers=SERVICE_HEADERS,
        )
        return res.status_code == 200
    except httpx.RequestError:
        return False


@app.post("/payments", response_model=PaymentOut, dependencies=[Depends(verify_gateway)])
async def process_payment(payment: PaymentIn, x_authenticated_user: str = Header(None)):
    # Validar el formato del id antes de usarlo en una URL interna
    if not ObjectId.is_valid(payment.order_id):
        raise HTTPException(status_code=400, detail="ID de pedido inválido")
    # La identidad la inyecta el gateway tras verificar el token
    if not x_authenticated_user:
        raise HTTPException(status_code=403, detail="Identidad no verificada")

    async with httpx.AsyncClient(timeout=5.0) as http:
        # 1. Consultar el pedido real en Orders
        try:
            res = await http.get(f"{ORDERS_URL}/orders/id/{payment.order_id}", headers=SERVICE_HEADERS)
        except httpx.RequestError:
            raise HTTPException(status_code=502, detail="Error al conectar con Orders")
        if res.status_code != 200:
            raise HTTPException(status_code=404, detail="Pedido no encontrado")
        order = res.json()

        # 2. Propiedad, estado y monto (el navegador no es fuente confiable)
        if order.get("cliente_email") != x_authenticated_user:
            raise HTTPException(status_code=403, detail="No puedes pagar un pedido ajeno")
        if order.get("estado") != "pendiente":
            raise HTTPException(
                status_code=409,
                detail=f"El pedido está en estado '{order.get('estado')}' y no admite un nuevo pago",
            )
        if payment.monto != order.get("total"):
            raise HTTPException(status_code=400, detail=f"Monto incorrecto. Total real: {order.get('total')}")

        # 3. Pasarela simulada (doble de prueba): rechazo -> compensación UNA sola vez
        if payment.tarjeta.endswith("0000"):
            restaurar = [{"id": str(i["id"]), "cantidad": 1} for i in order.get("items", [])]
            try:
                r = await http.post(f"{INVENTORY_URL}/products/restore", json=restaurar, headers=SERVICE_HEADERS)
                stock_restaurado = r.status_code == 200
            except httpx.RequestError:
                stock_restaurado = False
            # Al marcar el pedido como rechazado, un reintento ya no vuelve a restituir stock (409)
            await _marcar_pedido(http, payment.order_id, "rechazado")
            await collection.insert_one({
                "order_id": payment.order_id, "monto": payment.monto,
                "estado": "rechazado", "stock_restaurado": stock_restaurado,
            })
            if not stock_restaurado:
                raise HTTPException(
                    status_code=502,
                    detail="Pago rechazado, pero no se pudo devolver el stock: requiere conciliación",
                )
            raise HTTPException(status_code=400, detail="Tarjeta rechazada por el banco. Stock devuelto a la tienda.")

        # 4. Pago aprobado: registrar y marcar el pedido como pagado
        nuevo_pago = {"order_id": payment.order_id, "monto": payment.monto, "estado": "aprobado"}
        res_ins = await collection.insert_one(nuevo_pago)
        if not await _marcar_pedido(http, payment.order_id, "pagado"):
            raise HTTPException(
                status_code=502,
                detail="Pago registrado, pero no se pudo actualizar el pedido: requiere conciliación",
            )

    return PaymentOut(id=str(res_ins.inserted_id), order_id=payment.order_id,
                      monto=payment.monto, estado="aprobado")
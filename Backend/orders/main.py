import contextlib
import os
import secrets
import httpx
from fastapi import FastAPI, HTTPException, Header, Depends
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
from typing import List, Optional
from bson import ObjectId

MONGO_URI = "mongodb://localhost:27017"
DB_NAME = "dulce_hogar_orders"

client = None
db = None
collection = None

INTERNAL_GATEWAY_SECRET = os.getenv("INTERNAL_GATEWAY_SECRET")
if not INTERNAL_GATEWAY_SECRET:
    raise RuntimeError("INTERNAL_GATEWAY_SECRET no está configurado")

async def verify_gateway(x_gateway_secret: str = Header(None)):
    if not x_gateway_secret or not secrets.compare_digest(x_gateway_secret, INTERNAL_GATEWAY_SECRET):
        raise HTTPException(status_code=403, detail="Solicitud no autorizada")

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global client, db, collection
    client = AsyncIOMotorClient(MONGO_URI)
    db = client[DB_NAME]
    collection = db["orders"]
    yield
    client.close()

app = FastAPI(title="Orders Service - Dulce Hogar", lifespan=lifespan)

class OrderItem(BaseModel):
    id: str
    nombre: str
    precio: int

class OrderIn(BaseModel):
    cliente_email: str
    items: List[OrderItem]
    total: int
    idempotency_key: str

class OrderOut(OrderIn):
    id: str
    estado: str

@app.post("/orders", response_model=OrderOut, dependencies=[Depends(verify_gateway)])
async def create_order(order: OrderIn, x_authenticated_user: str = Header(None)):
    # 0. IDENTIDAD Y VALIDACIÓN BÁSICA (el gateway inyecta la identidad verificada)
    if x_authenticated_user != order.cliente_email:
        raise HTTPException(status_code=403, detail="No puedes crear pedidos a nombre de otro usuario")
    if not order.items:
        raise HTTPException(status_code=400, detail="El pedido debe incluir al menos un producto")

    # 1. CONTROL DE IDEMPOTENCIA (la clave se acota al cliente: otro usuario no recibe un pedido ajeno)
    pedido_existente = await collection.find_one({
        "idempotency_key": order.idempotency_key,
        "cliente_email": order.cliente_email
    })
    if pedido_existente:
        return OrderOut(
            id=str(pedido_existente["_id"]),
            cliente_email=pedido_existente["cliente_email"],
            items=pedido_existente["items"],
            total=pedido_existente["total"],
            idempotency_key=pedido_existente["idempotency_key"],
            estado=pedido_existente["estado"]
        )

    # 2. VALIDAR PRECIOS Y RESERVAR STOCK
    items_a_reservar = [{"id": item.id, "cantidad": 1} for item in order.items] 
    
    async with httpx.AsyncClient() as client:
        try:
            # A. Consultamos los productos reales al inventario
            res_prod = await client.get(
                "http://127.0.0.1:9200/products",
                headers={"X-Gateway-Secret": os.getenv("INTERNAL_GATEWAY_SECRET")}
            )
            if res_prod.status_code != 200:
                raise HTTPException(status_code=502, detail="Inventory no disponible")
            productos_reales = res_prod.json()
            
            # B. Calculamos el total real sumando los precios de la base de datos
            total_real = 0
            items_reales = []  # se guardan los datos del catálogo, no los enviados por el navegador
            for item in order.items:
                prod_db = next((p for p in productos_reales if str(p["id"]) == str(item.id)), None)
                if not prod_db:
                    raise HTTPException(status_code=404, detail=f"Producto {item.nombre} no existe en el catálogo")
                total_real += prod_db["precio"]
                items_reales.append({"id": str(prod_db["id"]), "nombre": prod_db["nombre"], "precio": prod_db["precio"]})

            # C. Si el total enviado por el frontend NO coincide, rebotamos el pedido
            if order.total != total_real:
                raise HTTPException(status_code=400, detail="El precio total ha sido alterado. Intento de fraude bloqueado.")

            # D. Ahora sí, reservamos el stock
            res = await client.post(
                "http://127.0.0.1:9200/products/reserve",
                json=items_a_reservar,
                headers={"X-Gateway-Secret": os.getenv("INTERNAL_GATEWAY_SECRET")}
            )
            if res.status_code != 200:
                error_msg = res.json().get("detail", "Error al reservar stock")
                raise HTTPException(status_code=400, detail=error_msg)
        except httpx.RequestError:
            raise HTTPException(status_code=502, detail="Error de comunicación con Inventory")

    # 3. GUARDAR NUEVO PEDIDO
    nuevo_pedido = order.model_dump()
    nuevo_pedido["items"] = items_reales
    nuevo_pedido["estado"] = "pendiente"
    
    res = await collection.insert_one(nuevo_pedido)
    doc = await collection.find_one({"_id": res.inserted_id})
    
    return OrderOut(
        id=str(doc["_id"]),
        cliente_email=doc["cliente_email"],
        items=doc["items"],
        total=doc["total"],
        idempotency_key=doc["idempotency_key"],
        estado=doc["estado"]
    )

@app.get("/orders/id/{order_id}", dependencies=[Depends(verify_gateway)])
async def get_order_by_id(order_id: str):
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="ID inválido")
    doc = await collection.find_one({"_id": ObjectId(order_id)})
    if not doc:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return {
        "id": str(doc["_id"]),
        "cliente_email": doc["cliente_email"],
        "total": doc["total"],
        "estado": doc["estado"],
        "items": doc["items"]
    }

@app.get("/orders/{email}", dependencies=[Depends(verify_gateway)])
async def get_orders_by_client(email: str):
    cursor = collection.find({"cliente_email": email})
    orders = []
    async for doc in cursor:
        orders.append({
            "id": str(doc["_id"]),
            "cliente_email": doc["cliente_email"],
            "total": doc["total"],
            "estado": doc["estado"],
            "items": doc["items"]
        })
    return orders

class OrderStatusUpdate(BaseModel):
    estado: str

@app.patch("/orders/{order_id}/estado", dependencies=[Depends(verify_gateway)])
async def update_order_status(order_id: str, payload: OrderStatusUpdate):
    if not ObjectId.is_valid(order_id):
        raise HTTPException(status_code=400, detail="ID inválido")
    res = await collection.update_one(
        {"_id": ObjectId(order_id)},
        {"$set": {"estado": payload.estado}}
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return {"order_id": order_id, "estado": payload.estado}
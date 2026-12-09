import contextlib
import os
import secrets
from fastapi import FastAPI, HTTPException, Header, Depends
from motor.motor_asyncio import AsyncIOMotorClient
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field
from typing import List
from bson import ObjectId

MONGO_URI = "mongodb://localhost:27017"
DB_NAME = "dulce_hogar_clients"

client = None
db = None
collection = None
messages = None

INTERNAL_GATEWAY_SECRET = os.getenv("INTERNAL_GATEWAY_SECRET")
if not INTERNAL_GATEWAY_SECRET:
    raise RuntimeError("INTERNAL_GATEWAY_SECRET no está configurado")

async def verify_gateway(x_gateway_secret: str = Header(None)):
    if not x_gateway_secret or not secrets.compare_digest(x_gateway_secret, INTERNAL_GATEWAY_SECRET):
        raise HTTPException(status_code=403, detail="Solicitud no autorizada")

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global client, db, collection, messages
    client = AsyncIOMotorClient(MONGO_URI)
    db = client[DB_NAME]
    collection = db["clients"]
    messages = db["contact_messages"]
    yield
    client.close()

app = FastAPI(title="Clients Service - Dulce Hogar", lifespan=lifespan)

class ClientIn(BaseModel):
    nombre: str
    email: str

class ClientOut(BaseModel):
    id: str
    nombre: str
    email: str

@app.post("/clients", response_model=ClientOut, status_code=201, dependencies=[Depends(verify_gateway)])
async def create_client(client_data: ClientIn):
    # Verificar si el correo ya existe
    existe = await collection.find_one({"email": client_data.email})
    if existe:
        raise HTTPException(status_code=400, detail="El correo ya está registrado")
    
    res = await collection.insert_one(client_data.model_dump())
    doc = await collection.find_one({"_id": res.inserted_id})
    return ClientOut(id=str(doc["_id"]), nombre=doc["nombre"], email=doc["email"])

@app.get("/clients/{email}", response_model=ClientOut, dependencies=[Depends(verify_gateway)])
async def get_client(email: str, x_authenticated_user: str = Header(None)):
    # 1. Verificamos que el usuario autenticado sea el mismo dueño del perfil
    if not x_authenticated_user or x_authenticated_user != email:
        raise HTTPException(status_code=403, detail="No tienes permiso para ver este perfil")
    
    # 2. Buscamos al cliente
    doc = await collection.find_one({"email": email})
    if not doc:
        raise HTTPException(status_code=404, detail="Cliente no encontrado")
    return ClientOut(id=str(doc["_id"]), nombre=doc["nombre"], email=doc["email"])


# ------------------------------------------------------------------
# Mensajes del formulario de contacto
# ------------------------------------------------------------------
class ContactIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    nombre: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    mensaje: str = Field(min_length=10, max_length=2000)

@app.post("/contact", status_code=201, dependencies=[Depends(verify_gateway)])
async def create_contact(data: ContactIn):
    doc = data.model_dump()
    doc["fecha"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    doc["estado"] = "recibido"
    res = await messages.insert_one(doc)
    return {"id": str(res.inserted_id), "estado": "recibido"}

@app.get("/contact", dependencies=[Depends(verify_gateway)])
async def list_contact():
    salida = []
    async for d in messages.find({}).sort("_id", -1).limit(50):
        salida.append({
            "id": str(d["_id"]), "nombre": d["nombre"], "email": d["email"],
            "mensaje": d["mensaje"], "fecha": d.get("fecha", ""), "estado": d.get("estado", "recibido"),
        })
    return salida
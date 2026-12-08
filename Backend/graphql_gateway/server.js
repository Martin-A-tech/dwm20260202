const crypto = require('crypto');
const express = require('express');
const { ApolloServer, gql } = require('apollo-server-express');
const { GraphQLError } = require('graphql');
const axios = require('axios');

const INVENTORY_URL = 'http://127.0.0.1:9200';
const ORDERS_URL = 'http://127.0.0.1:9400';
const GATEWAY_SECRET = (process.env.GATEWAY_SECRET || '').trim();
const MAX_DEPTH = 5; // profundidad máxima de consulta

if (!GATEWAY_SECRET) {
  console.error('GATEWAY_SECRET no está configurado');
  process.exit(1);
}

const typeDefs = gql`
  type Producto {
    id: ID!
    nombre: String!
    precio: Int!
    stock: Int!
  }

  type ItemPedido {
    id: String!
    nombre: String!
    precio: Int!
  }

  type Pedido {
    id: ID!
    cliente_email: String!
    total: Int!
    estado: String!
    items: [ItemPedido]
    productos_detallados: [Producto]
  }

  type Query {
    getProductos: [Producto]
    getPedidosCliente(email: String!): [Pedido]
    getPedidoConDetalles(id: String!, email: String!): Pedido
  }
`;

const headersServicio = { 'X-Gateway-Secret': GATEWAY_SECRET };

// Identidad verificada por el gateway (el navegador no puede inyectarla: el gateway la sobrescribe)
function autorizar(context, email, mensaje) {
  const authUser = (context.req.headers['x-authenticated-user'] || '').trim();
  const rolesRaw = (context.req.headers['x-authenticated-roles'] || '').trim();
  const roles = rolesRaw ? rolesRaw.split(',').map(r => r.trim()) : [];
  if (!authUser || (authUser !== email && !roles.includes('operador'))) {
    throw new Error(mensaje);
  }
}

async function pedidosDe(email) {
  try {
    const res = await axios.get(`${ORDERS_URL}/orders/${encodeURIComponent(email)}`, {
      headers: headersServicio, timeout: 5000
    });
    return res.data;
  } catch (error) {
    console.error('Error consultando Orders:', error.message);
    throw new Error('Orders no disponible: no se pudieron obtener los pedidos');
  }
}

const resolvers = {
  Query: {
    getProductos: async (_, __, context) => {
      return context.getInventario();
    },
    getPedidosCliente: async (_, { email }, context) => {
      autorizar(context, email, 'No tienes permiso para ver los pedidos de este usuario');
      return pedidosDe(email);
    },
    getPedidoConDetalles: async (_, { id, email }, context) => {
      autorizar(context, email, 'No tienes permiso para consultar este pedido');
      const pedidos = await pedidosDe(email);
      const pedido = pedidos.find(p => String(p.id) === String(id));
      if (!pedido) {
        throw new Error('Pedido no encontrado para este cliente');
      }
      return pedido;
    }
  },
  // Agregación Orders + Inventory: los detalles de producto vienen del servicio Inventory.
  // Si Inventory falla, el campo queda en null Y la respuesta incluye un error explícito
  // (el detalle no se presenta como información completa).
  Pedido: {
    productos_detallados: async (pedido, _args, context) => {
      try {
        const productos = await context.getInventario();
        const ids = new Set((pedido.items || []).map(i => String(i.id)));
        return productos.filter(p => ids.has(String(p.id)));
      } catch (error) {
        console.error('Error consultando Inventory:', error.message);
        throw new Error('Inventory no disponible: el detalle de productos está incompleto');
      }
    }
  }
};

// Límite de profundidad de consulta (sin dependencias externas)
const depthLimit = (max) => (context) => {
  const fragments = {};
  context.getDocument().definitions.forEach(d => {
    if (d.kind === 'FragmentDefinition') fragments[d.name.value] = d;
  });
  const depthOf = (node, seen) => {
    if (!node.selectionSet) return 0;
    let d = 0;
    for (const sel of node.selectionSet.selections) {
      if (sel.kind === 'Field') {
        d = Math.max(d, 1 + depthOf(sel, seen));
      } else if (sel.kind === 'InlineFragment') {
        d = Math.max(d, depthOf(sel, seen));
      } else if (sel.kind === 'FragmentSpread') {
        const name = sel.name.value;
        if (!seen.has(name) && fragments[name]) {
          d = Math.max(d, depthOf(fragments[name], new Set([...seen, name])));
        }
      }
    }
    return d;
  };
  return {
    OperationDefinition(node) {
      const depth = depthOf(node, new Set());
      if (depth > max) {
        context.reportError(new GraphQLError(
          `La consulta excede la profundidad máxima permitida (${max}); profundidad: ${depth}`, [node]
        ));
      }
    }
  };
};

function secretoValido(provisto) {
  const a = Buffer.from(provisto || '');
  const b = Buffer.from(GATEWAY_SECRET);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

async function startServer() {
  try {
    const app = express();

    // --- MIDDLEWARE DE SEGURIDAD: solo el API Gateway (con el secreto de servicio) puede llamar ---
    app.use('/graphql', (req, res, next) => {
      const provisto = (req.headers['x-gateway-secret'] || '').trim();
      if (!provisto || !secretoValido(provisto)) {
        console.log('[BLOQUEADO] Intento de acceso directo al GraphQL Gateway sin secreto válido.');
        return res.status(403).json({ error: 'Acceso directo denegado. Se requiere X-Gateway-Secret.' });
      }
      next();
    });

    const server = new ApolloServer({
      typeDefs,
      resolvers,
      validationRules: [depthLimit(MAX_DEPTH)],
      context: ({ req }) => {
        // Una sola consulta a Inventory por solicitud, aunque haya muchos pedidos o ítems
        let inventario = null;
        return {
          req,
          getInventario: () => {
            if (!inventario) {
              inventario = axios.get(`${INVENTORY_URL}/products`, { headers: headersServicio, timeout: 5000 })
                .then(r => r.data);
            }
            return inventario;
          }
        };
      }
    });

    await server.start();
    server.applyMiddleware({ app, path: '/graphql' });

    // Solo escucha en la interfaz local: el acceso externo pasa por el API Gateway
    app.listen(8090, '127.0.0.1', () => {
      console.log('GraphQL Gateway (privado) en http://127.0.0.1:8090/graphql');
    });
  } catch (error) {
    console.error('ERROR AL INICIAR EL SERVIDOR:', error);
  }
}

startServer();
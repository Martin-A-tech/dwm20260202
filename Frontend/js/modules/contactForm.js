const API = 'http://localhost:8000';

// Escapa texto antes de insertarlo como HTML
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export const initContactForm = () => {
  const contactForm = document.getElementById('contact-form');
  const contactName = document.getElementById('contact-name');
  const contactEmail = document.getElementById('contact-email');
  const contactMessage = document.getElementById('contact-message');

  if (!contactForm) return;

  const submitBtn = contactForm.querySelector('button[type="submit"]');

  [contactName, contactEmail, contactMessage].forEach(input => {
    if (input) {
      input.addEventListener('input', () => {
        input.classList.remove('is-invalid');
      });
    }
  });

  contactForm.addEventListener('submit', async (event) => {
    event.preventDefault();

    const nombreValue = contactName.value.trim();
    const emailValue = contactEmail.value.trim();
    const mensajeValue = contactMessage.value.trim();

    try {
      if (nombreValue.length < 2) {
        contactName.classList.add('is-invalid');
        throw new Error('El nombre debe tener al menos 2 caracteres.');
      }
      if (!emailValue.includes('@') || !emailValue.includes('.')) {
        contactEmail.classList.add('is-invalid');
        throw new Error('Debes ingresar un correo electrónico válido.');
      }
      if (mensajeValue.length < 10) {
        contactMessage.classList.add('is-invalid');
        throw new Error('El mensaje debe tener al menos 10 caracteres.');
      }
    } catch (error) {
      alert(`❌ Por favor corrige lo siguiente:\n${error.message}`);
      return;
    }

    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = 'Enviando...';
    }

    try {
      // El mensaje se envía al API Gateway, que lo guarda en el servicio Clients
      const res = await fetch(`${API}/api/contact`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ nombre: nombreValue, email: emailValue, mensaje: mensajeValue })
      });

      // El mensaje de éxito solo se muestra si el servidor confirmó el registro (201)
      if (res.status !== 201) {
        let detalle = `Error ${res.status}`;
        try {
          const data = await res.json();
          if (typeof data.detail === 'string') detalle = data.detail;
          else if (Array.isArray(data.detail)) detalle = data.detail.map(d => d.msg).join('; ');
        } catch (e) { /* respuesta sin JSON */ }
        throw new Error(detalle);
      }

      contactForm.innerHTML = `
        <div class="alert alert-success text-center p-5 shadow-sm rounded-4 border-0" style="background-color: #d1e7dd;">
          <h2 class="fw-bold mb-3 text-success">¡Mensaje Enviado! 🥐</h2>
          <p class="fs-5 text-dark mb-4">
            Gracias <strong>${esc(nombreValue)}</strong>. Hemos recibido tu consulta y te responderemos a <strong>${esc(emailValue)}</strong> lo antes posible.
          </p>
          <button class="btn btn-success rounded-pill px-4 py-2" onclick="location.reload()">
            Enviar otro mensaje
          </button>
        </div>
      `;
    } catch (error) {
      alert(`❌ No pudimos enviar tu mensaje:\n${error.message}`);
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = 'Enviar Mensaje';
      }
    }
  });
};
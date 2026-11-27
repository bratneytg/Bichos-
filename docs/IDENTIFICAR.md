# Reconocer tus dispositivos

## Desde el dashboard

* **"Este dispositivo"**: abre el dashboard desde tu móvil, tu PC, tu tablet... y la fila de ese aparato aparece marcada. Es la forma más rápida de saber cuál es cuál: pulsa **Renombrar** (ponle "Móvil de Ana") y **Confiar**.
* **Detalles** en cada fila muestra todo lo que Bicho sabe: nombre en la red, nombre que el aparato anuncia (p. ej. "Salón TV"), modelo, fabricante, servicios, puertos abiertos, cómo se conecta (wifi/cable si el router está configurado), primera y última vez visto.
* El icono y el tipo son **estimaciones** (por puertos, servicios, nombre y modelo). Si Bicho se equivoca, corrígelo: el valor que pongas tú manda.
* Los nuevos dispositivos llegan como **desconocidos** y generan un aviso hasta que los marques como de confianza.

## Cómo ver los datos desde el propio dispositivo

Para comparar con lo que muestra Bicho (IP y MAC):

| Dispositivo | Dónde mirar |
|---|---|
| **Android** | Ajustes → Wi-Fi → tu red (⚙️) → detalles/avanzado: IP y "Dirección MAC". Ahí también se elige MAC aleatoria o la del dispositivo. |
| **iPhone / iPad** | Ajustes → Wi-Fi → (i) junto a tu red: IP y "Dirección Wi-Fi privada". |
| **Windows** | `ipconfig /all` en PowerShell: "Dirección física" y "Dirección IPv4" del adaptador Wi-Fi. |
| **Mac** | Ajustes del Sistema → Red → Wi-Fi → Detalles: TCP/IP (IP) y Hardware (MAC). |
| **Linux** | `ip -br addr` (IP) e `ip -br link` (MAC). |
| **TV, consolas, impresoras** | Ajustes → Red → Información/Estado de la conexión. |

Los nombres de menú cambian un poco según el modelo y la versión.

## MAC privada (aleatoria)

Los móviles modernos y Windows pueden inventarse una MAC distinta para cada red wifi. Por eso Bicho marca algunos dispositivos como "MAC privada" y **no reconoce su fabricante**: no es un fallo ni un intruso. La dirección que usa en tu casa es estable, así que puedes reconocerlo igualmente con "este dispositivo" o comparando la MAC que muestra el propio aparato en tus ajustes de wifi (tabla de arriba). Desactivar la MAC privada en tu red doméstica también funciona, pero pierdes algo de privacidad frente a otras redes.

## Un dispositivo que no reconoces

1. **Detalles**: el fabricante, el nombre y los servicios suelen delatarlo (impresora, TV, altavoz...).
2. **Apaga el wifi** de los aparatos de casa uno a uno: el que pase a "sin conexión" es ese. Tarda hasta ~4 minutos (`offline_after`); pulsa **Escanear** para acelerarlo.
3. Compara con la lista de tu router (Fritz!Box: *Heimnetz → Netzwerk*), que muestra los nombres que cada aparato le dio.
4. Si no lo identificas: déjalo como **desconocido**, usa **Cortar Internet** si el router lo permite y, si sigue sin cuadrar, **cambia la contraseña del wifi**.

## Un aviso importante

Los nombres que un dispositivo anuncia (nombre de equipo, "friendly name") **los decide él mismo y no están verificados**. Cualquiera en tu wifi podría llamar a su aparato "iPhone de Ana". Úsalos como pista, no como prueba: para decidir si algo es de confianza, mira la MAC y la ficha completa, o confírmalo con el propio dispositivo.

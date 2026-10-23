/* Starts Swagger UI for /api/docs (development only). A separate file because the
 * Content-Security-Policy allows no inline scripts. */
window.SwaggerUIBundle({
  url: '/api/openapi.json',
  dom_id: '#swagger-ui',
  deepLinking: true,
});

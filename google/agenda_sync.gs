/**
 * JurídicoSmart → Google Agenda (conta do escritório).
 * Roda sozinho a cada 15 minutos: cria/atualiza os prazos (dia inteiro, com lembrete) e as audiências
 * (com hora e endereço da vara) e remove os eventos de prazos que foram cumpridos ou descartados.
 * Não guarda senha: na 1ª execução pede autorização ao JurídicoSmart (pareamento, como o robô).
 */
var SITE = 'https://juridicosmart.onrender.com';

function _token() {
  var p = PropertiesService.getScriptProperties();
  var tok = p.getProperty('token');
  if (tok) {
    var st = UrlFetchApp.fetch(SITE + '/api/robo/status', {headers: {'X-Robo-Token': tok}, muteHttpExceptions: true});
    if (st.getResponseCode() == 200 && JSON.parse(st.getContentText()).aprovado) return tok;
  }
  var r = UrlFetchApp.fetch(SITE + '/api/robo/parear', {method: 'post', contentType: 'application/json',
    payload: JSON.stringify({dispositivo: 'Google Agenda'}), muteHttpExceptions: true});
  var d = JSON.parse(r.getContentText());
  p.setProperty('token', d.token);
  Logger.log('Aprovar no JurídicoSmart: ' + d.aprovar_em);
  return null;  // ainda não aprovado: tenta de novo na próxima rodada
}

function sincronizar() {
  var tok = _token();
  if (!tok) return;
  var r = UrlFetchApp.fetch(SITE + '/api/agenda/feed', {headers: {'X-Robo-Token': tok}, muteHttpExceptions: true});
  if (r.getResponseCode() != 200) { Logger.log('Feed: HTTP ' + r.getResponseCode()); return; }
  var eventos = JSON.parse(r.getContentText()).eventos;
  var cal = CalendarApp.getDefaultCalendar();
  var props = PropertiesService.getScriptProperties();
  var todas = props.getProperties();
  var vistos = {};
  eventos.forEach(function (e) {
    var chave = 'ev:' + e.id;
    vistos[chave] = true;
    var assinatura = Utilities.base64Encode(Utilities.computeDigest(Utilities.DigestAlgorithm.MD5,
      JSON.stringify([e.titulo, e.data, e.hora, e.local, e.descricao])));
    var antigo = todas[chave] ? JSON.parse(todas[chave]) : null;
    if (antigo && antigo.h === assinatura) return;
    if (antigo) { try { cal.getEventById(antigo.g).deleteEvent(); } catch (x) {} }
    var p = e.data.split('-').map(Number), ev;
    if (e.hora) {
      var h = e.hora.split(':').map(Number);
      var ini = new Date(p[0], p[1] - 1, p[2], h[0], h[1]);
      ev = cal.createEvent(e.titulo, ini, new Date(ini.getTime() + 3600000), {description: e.descricao, location: e.local || ''});
      ev.setColor(CalendarApp.EventColor.BLUE);
      ev.addPopupReminder(24 * 60); ev.addPopupReminder(120);
    } else {
      ev = cal.createAllDayEvent(e.titulo, new Date(p[0], p[1] - 1, p[2]), {description: e.descricao, location: e.local || ''});
      ev.setColor(CalendarApp.EventColor.RED);
      ev.addPopupReminder(15 * 60);   // véspera, 9h
      ev.addEmailReminder(15 * 60);
    }
    props.setProperty(chave, JSON.stringify({g: ev.getId(), h: assinatura}));
  });
  Object.keys(todas).forEach(function (k) {
    if (k.indexOf('ev:') === 0 && !vistos[k]) {
      try { cal.getEventById(JSON.parse(todas[k]).g).deleteEvent(); } catch (x) {}
      props.deleteProperty(k);
    }
  });
}

function instalar() {
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('sincronizar').timeBased().everyMinutes(15).create();
  sincronizar();
}

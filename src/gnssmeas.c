/* gnssmeas.c - emisor continuo de medidas GNSS en NDJSON (HAL MTK, HIDL 2.1)
 *
 * Salida (stdout), una línea por época:
 *   {"type":"ready"}
 *   {"type":"meas","epoch":N,"clock":{...},"sv":[{...},...]}
 *
 * Uso: gnssmeas [-i segundos]   (por defecto infinito)
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <glib.h>
#include <gbinder.h>

#define M_SIZE 224
#define C_OFF 16            /* inicio de GnssClock dentro del buffer 1 */

static volatile int g_run = 1;
static guint32 g_epoch = 0;

typedef struct {
    guint32 v10_flags;
    gint16 svid;
    guint8 constellation;
    guint8 pad0;
    gdouble time_offset_ns;
    guint32 state;
    guint32 pad1;
    gint64 rx_ns;
    gint64 rx_unc;
    gdouble cn0;
    gdouble prr;
    gdouble prr_unc;
    guint16 adr_state;
    guint8 pad2[6];
    gdouble adr;
    gdouble adr_unc;
    gfloat carrier_freq;
    guint32 pad3;
    gint64 carrier_cycles;
    gdouble carrier_phase;
    gdouble carrier_phase_unc;
    guint8 multipath;
    guint8 pad4[7];
    gdouble snr;
    gdouble agc;
    guint64 code_ptr;
    guint32 code_len;
    guint8 code_owns;
    guint8 pad5[3];
    guint32 state2;
    guint8 constellation2;
    guint8 pad6[3];
    guint32 flags21;
    guint32 pad7;
    gdouble full_isb;
    gdouble full_isb_unc;
    gdouble sat_isb;
    gdouble sat_isb_unc;
    gdouble baseband_cn0;
} Meas21;

static void emit(const guint8* hdr, guint64 vecptr, guint32 count)
{
    const guint8* c = hdr + C_OFF;
    gint16 flags16, leap;
    gint64 time_ns, full_bias;
    gdouble t_unc, bias, bias_unc, drift, drift_unc;
    guint32 hwdisc;

    memcpy(&flags16, c + 0, 2);
    memcpy(&leap, c + 2, 2);
    memcpy(&time_ns, c + 8, 8);
    memcpy(&t_unc, c + 16, 8);
    memcpy(&full_bias, c + 24, 8);
    memcpy(&bias, c + 32, 8);
    memcpy(&bias_unc, c + 40, 8);
    memcpy(&drift, c + 48, 8);
    memcpy(&drift_unc, c + 56, 8);
    memcpy(&hwdisc, c + 64, 4);

    g_epoch++;
    printf("{\"type\":\"meas\",\"epoch\":%u,\"clock\":{\"flags\":%d,\"leap\":%d,"
           "\"time_ns\":%lld,\"time_unc\":%.1f,\"full_bias\":%lld,\"bias\":%.3f,"
           "\"bias_unc\":%.3f,\"drift\":%.6f,\"drift_unc\":%.6f,\"hwdisc\":%u},\"sv\":[",
           g_epoch, flags16, leap, (long long)time_ns, t_unc,
           (long long)full_bias, bias, bias_unc, drift, drift_unc, hwdisc);

    if (vecptr && count) {
        const guint8* p = (const guint8*)(guintptr)vecptr;
        for (guint32 i = 0; i < count && i < 64; i++) {
            Meas21 m;
            memcpy(&m, p + i * M_SIZE, sizeof(m));
            if (i) putchar(',');
            printf("{\"id\":%d,\"sys\":%u,\"state\":%u,\"flags\":%u,\"rx\":%lld,"
                   "\"rx_unc\":%lld,\"cn0\":%.2f,\"prr\":%.3f,\"prr_unc\":%.3f,"
                   "\"adr_state\":%u,\"adr\":%.4f,\"adr_unc\":%.4f,"
                   "\"freq\":%.0f,\"cycles\":%lld,\"cp\":%.4f,\"cp_unc\":%.4f,"
                   "\"snr\":%.2f,\"mp\":%u,\"bb_cn0\":%.2f,\"t_off\":%.1f}",
                   m.svid, m.constellation, m.state, m.flags21,
                   (long long)m.rx_ns, (long long)m.rx_unc, m.cn0,
                   m.prr, m.prr_unc, m.adr_state, m.adr, m.adr_unc,
                   m.carrier_freq, (long long)m.carrier_cycles,
                   m.carrier_phase, m.carrier_phase_unc,
                   m.snr, m.multipath, m.baseband_cn0, m.time_offset_ns);
        }
    }
    printf("]}\n");
    fflush(stdout);
}

static GBinderLocalReply* on_transact(GBinderLocalObject* obj,
                                      GBinderRemoteRequest* req, guint code,
                                      guint flags, int* status, void* user_data)
{
    (void)obj; (void)flags; (void)user_data;
    GBinderReader r;
    gbinder_remote_request_init_reader(req, &r);
    if (code == 4) {
        GBinderBuffer* b1 = gbinder_reader_read_buffer(&r);
        if (b1 && b1->size >= 144) {
            const guint8* d = b1->data;
            guint64 vptr = 0;
            guint32 count = 0;
            memcpy(&vptr, d, 8);
            memcpy(&count, d + 8, 4);
            emit(d, vptr, count);
            gbinder_buffer_free(b1);
        }
    }
    *status = 0;
    return NULL;
}

static void on_sig(int s) { (void)s; g_run = 0; }

int main(int argc, char** argv)
{
    int st = 0;
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);

    GBinderServiceManager* sm = gbinder_servicemanager_new("/dev/hwbinder");
    if (!sm) { fprintf(stderr, "no hwbinder\n"); return 1; }
    GBinderRemoteObject* o = gbinder_servicemanager_get_service_sync(
        sm, "android.hardware.gnss@2.1::IGnss/default", &st);
    if (!o) { fprintf(stderr, "sin servicio %d\n", st); return 1; }

    GBinderClientIfaceInfo i10[] = {{"android.hardware.gnss@1.0::IGnss", 18}};
    GBinderClient* c10 = gbinder_client_new2(o, i10, 1);
    GBinderLocalRequest* rq = gbinder_client_new_request2(c10, 2);
    GBinderRemoteReply* rp = gbinder_client_transact_sync_reply(c10, 2, rq, &st);
    gbinder_local_request_unref(rq);
    if (rp) gbinder_remote_reply_unref(rp);
    if (st) { fprintf(stderr, "start %d\n", st); return 1; }

    GBinderClientIfaceInfo i21[] = {{"android.hardware.gnss@2.1::IGnss", 40}};
    GBinderClient* c21 = gbinder_client_new2(o, i21, 1);
    rq = gbinder_client_new_request2(c21, 35);
    rp = gbinder_client_transact_sync_reply(c21, 35, rq, &st);
    gbinder_local_request_unref(rq);
    if (!rp || st) { fprintf(stderr, "getExtMeas %d\n", st); return 1; }
    GBinderReader r;
    gbinder_remote_reply_init_reader(rp, &r);
    gint32 h = 0;
    gbinder_reader_read_int32(&r, &h);
    GBinderRemoteObject* meas = gbinder_reader_read_object(&r);
    gbinder_remote_reply_unref(rp);
    if (!meas) { fprintf(stderr, "medidas nulas\n"); return 1; }

    const char* cbi[] = {"android.hardware.gnss@2.1::IGnssMeasurementCallback", NULL};
    GBinderLocalObject* cb = gbinder_servicemanager_new_local_object2(sm, cbi, on_transact, NULL);
    GBinderClientIfaceInfo im[] = {{"android.hardware.gnss@2.1::IGnssMeasurement", 5}};
    GBinderClient* cm = gbinder_client_new2(meas, im, 1);
    rq = gbinder_client_new_request2(cm, 5);
    gbinder_local_request_append_local_object(rq, cb);
    gbinder_local_request_append_bool(rq, TRUE);
    rp = gbinder_client_transact_sync_reply(cm, 5, rq, &st);
    gbinder_local_request_unref(rq);
    if (rp) gbinder_remote_reply_unref(rp);
    if (st) { fprintf(stderr, "setCallback %d\n", st); return 1; }
    printf("{\"type\":\"ready\"}\n");
    fflush(stdout);

    GMainLoop* loop = g_main_loop_new(NULL, FALSE);
    while (g_run) {
        g_main_context_iteration(NULL, TRUE);
    }
    g_main_loop_unref(loop);
    printf("{\"type\":\"bye\"}\n");
    return 0;
}

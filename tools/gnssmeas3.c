/* gnssmeas3.c - medidas GNSS 2.1 del HAL MTK (libgbinder)
 *
 * GnssData (buffer 1) = vec<GnssMeasurement> (16B) + GnssClock + elapsedRealtime
 * vec data (buffer 2) = count * 216 bytes, struct 2.1 anidado:
 *   v1_0 (144B) + string codeType (16B) + state (4) + const (1) + pad
 *   + flags (4) + 4 doubles ISB + basebandCN0
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <glib.h>
#include <gbinder.h>

#define M_SIZE 216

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

static guint32 g_ep = 0, g_n = 0;
static int g_dumped = 0;

static void parse(const guint8* p, gsize count, gsize stride)
{
    g_ep++; g_n += count;
    printf("E,%u,%zu\n", g_ep, count);
    for (gsize i = 0; i < count; i++) {
        Meas21 m;
        if (stride < sizeof(m)) break;
        memcpy(&m, p + i * stride, sizeof(m));
        printf("M,%d,%u,0x%08x,%lld,%lld,%.1f,%.3f,0x%04x,%.4f,%.4f,%.0f,%lld,%.4f,%.4f,%.1f,0x%08x,%.1f,0x%08x\n",
               m.svid, m.constellation, m.state,
               (long long)m.rx_ns, (long long)m.rx_unc, m.cn0,
               m.prr, m.adr_state, m.adr, m.adr_unc,
               m.carrier_freq, (long long)m.carrier_cycles,
               m.carrier_phase, m.carrier_phase_unc,
               m.snr, m.flags21, m.baseband_cn0, m.v10_flags);
    }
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
        if (!b1) {
            printf("# sin buffer\n"); fflush(stdout);
        } else {
            const guint8* d = b1->data;
            guint64 vptr = 0;
            guint32 count = 0;
            memcpy(&vptr, d, 8);
            memcpy(&count, d + 8, 4);
            if (!g_dumped) {
                g_dumped = 1;
                printf("# b1=%zu vecptr=0x%llx count=%u\n", b1->size,
                       (unsigned long long)vptr, count);
                fflush(stdout);
            }
            if (vptr && count && count < 100) {
                parse((const guint8*)(guintptr)vptr, count, M_SIZE);
            }
            gbinder_buffer_free(b1);
        }
    }
    *status = 0;
    return NULL;
}

int main(int argc, char** argv)
{
    int dur = argc > 1 ? atoi(argv[1]) : 15;
    int st = 0;
    GBinderServiceManager* sm = gbinder_servicemanager_new("/dev/hwbinder");
    GBinderRemoteObject* o = gbinder_servicemanager_get_service_sync(
        sm, "android.hardware.gnss@2.1::IGnss/default", &st);
    if (!o) { fprintf(stderr, "sin servicio %d\n", st); return 1; }

    GBinderClientIfaceInfo i10[] = {{"android.hardware.gnss@1.0::IGnss", 18}};
    GBinderClient* c10 = gbinder_client_new2(o, i10, 1);
    GBinderLocalRequest* rq = gbinder_client_new_request2(c10, 2);
    GBinderRemoteReply* rp = gbinder_client_transact_sync_reply(c10, 2, rq, &st);
    gbinder_local_request_unref(rq);
    if (rp) gbinder_remote_reply_unref(rp);
    printf("# start %d\n", st);

    GBinderClientIfaceInfo i21[] = {{"android.hardware.gnss@2.1::IGnss", 40}};
    GBinderClient* c21 = gbinder_client_new2(o, i21, 1);
    rq = gbinder_client_new_request2(c21, 35);
    rp = gbinder_client_transact_sync_reply(c21, 35, rq, &st);
    gbinder_local_request_unref(rq);
    if (!rp || st) { fprintf(stderr, "getExtMeas %d\n", st); return 1; }
    GBinderReader r;
    gbinder_remote_reply_init_reader(rp, &r);
    gint32 h = 0; gbinder_reader_read_int32(&r, &h);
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
    printf("# setCallback %d\n", st);
    if (rp) gbinder_remote_reply_unref(rp);
    fflush(stdout);

    GMainLoop* loop = g_main_loop_new(NULL, FALSE);
    g_timeout_add_seconds(dur, (GSourceFunc)g_main_loop_quit, loop);
    g_main_loop_run(loop);
    printf("# fin ep=%u n=%u\n", g_ep, g_n);
    return 0;
}

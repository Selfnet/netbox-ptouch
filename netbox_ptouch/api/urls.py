from netbox.api.routers import NetBoxRouter

from .views import LabelPrinterViewSet

router = NetBoxRouter()
router.register('label-printers', LabelPrinterViewSet)

urlpatterns = router.urls

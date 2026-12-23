<?php

declare(strict_types=1);

namespace OCA\LocalCloudSso\Controller;

use OCP\AppFramework\Controller;
use OCP\AppFramework\Http\Attribute\NoCSRFRequired;
use OCP\AppFramework\Http\Attribute\PublicPage;
use OCP\AppFramework\Http\Attribute\UseSession;
use OCP\AppFramework\Http\RedirectResponse;
use OCP\IConfig;
use OCP\IRequest;
use OCP\IURLGenerator;
use OCP\IUserSession;

class OpenController extends Controller {
    public function __construct(
        string $appName,
        IRequest $request,
        private IUserSession $userSession,
        private IURLGenerator $urlGenerator,
        private IConfig $config,
    ) {
        parent::__construct($appName, $request);
    }

    #[PublicPage]
    #[NoCSRFRequired]
    #[UseSession]
    public function open(): RedirectResponse {
        if ($this->userSession->isLoggedIn()) {
            $this->userSession->logout();
        }
        $providerId = (int) $this->config->getAppValue('local_cloud_sso', 'oidc_provider_id', '1');
        if ($providerId < 1) {
            $providerId = 1;
        }
        return new RedirectResponse($this->urlGenerator->linkToRoute('user_oidc.login.login', [
            'providerId' => $providerId,
        ]));
    }
}

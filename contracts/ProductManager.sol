// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/**
 * @title ProductManager
 * @notice On-chain product registry for a decentralized store.
 *         Emits events that the Telegram bot can index via logs.
 *         The ENS contenthash is managed separately via the Public Resolver.
 */
contract ProductManager {
    address public owner;

    struct Product {
        string  id;
        string  name;
        string  description;
        uint256 priceWei;      // price in wei (for ETH payments)
        uint256 priceCents;    // price × 100 for fiat display
        string  currency;      // "EUR", "USD", "ETH", "USDC"
        string  category;
        string  imageIpfsCid;  // IPFS CID of product image
        string  url;
        bool    active;
    }

    mapping(string => Product) private _products;
    string[] private _ids;

    // ── Events ─────────────────────────────────────────────────────────────
    event ProductAdded(string indexed id, string name, uint256 priceCents, string currency);
    event ProductUpdated(string indexed id, string field, string value);
    event ProductRemoved(string indexed id);
    event ContentHashUpdated(string ipfsCid, uint256 timestamp);

    modifier onlyOwner() {
        require(msg.sender == owner, "Not owner");
        _;
    }

    constructor() {
        owner = msg.sender;
    }

    function transferOwnership(address newOwner) external onlyOwner {
        require(newOwner != address(0), "Zero address");
        owner = newOwner;
    }

    // ── Product CRUD ────────────────────────────────────────────────────────

    function addProduct(
        string calldata id,
        string calldata name,
        string calldata description,
        uint256 priceCents,
        string calldata currency,
        string calldata category,
        string calldata imageIpfsCid,
        string calldata url
    ) external onlyOwner {
        require(bytes(_products[id].id).length == 0, "ID exists");
        _products[id] = Product({
            id:           id,
            name:         name,
            description:  description,
            priceWei:     0,
            priceCents:   priceCents,
            currency:     currency,
            category:     category,
            imageIpfsCid: imageIpfsCid,
            url:          url,
            active:       true
        });
        _ids.push(id);
        emit ProductAdded(id, name, priceCents, currency);
    }

    function updateProductName(string calldata id, string calldata value) external onlyOwner {
        _requireExists(id);
        _products[id].name = value;
        emit ProductUpdated(id, "name", value);
    }

    function updateProductPrice(string calldata id, uint256 priceCents, string calldata currency) external onlyOwner {
        _requireExists(id);
        _products[id].priceCents = priceCents;
        _products[id].currency = currency;
        emit ProductUpdated(id, "price", _uint2str(priceCents));
    }

    function updateProductActive(string calldata id, bool active) external onlyOwner {
        _requireExists(id);
        _products[id].active = active;
        emit ProductUpdated(id, "active", active ? "true" : "false");
    }

    function updateProductImage(string calldata id, string calldata ipfsCid) external onlyOwner {
        _requireExists(id);
        _products[id].imageIpfsCid = ipfsCid;
        emit ProductUpdated(id, "image", ipfsCid);
    }

    function removeProduct(string calldata id) external onlyOwner {
        _requireExists(id);
        delete _products[id];
        // remove from ids array
        for (uint i = 0; i < _ids.length; i++) {
            if (keccak256(bytes(_ids[i])) == keccak256(bytes(id))) {
                _ids[i] = _ids[_ids.length - 1];
                _ids.pop();
                break;
            }
        }
        emit ProductRemoved(id);
    }

    // ── IPFS / ENS tracking ─────────────────────────────────────────────────

    function recordContentHash(string calldata ipfsCid) external onlyOwner {
        emit ContentHashUpdated(ipfsCid, block.timestamp);
    }

    // ── Views ───────────────────────────────────────────────────────────────

    function getProduct(string calldata id) external view returns (Product memory) {
        _requireExists(id);
        return _products[id];
    }

    function listIds() external view returns (string[] memory) {
        return _ids;
    }

    function productCount() external view returns (uint256) {
        return _ids.length;
    }

    // ── Internal ────────────────────────────────────────────────────────────

    function _requireExists(string calldata id) internal view {
        require(bytes(_products[id].id).length > 0, "Product not found");
    }

    function _uint2str(uint256 v) internal pure returns (string memory) {
        if (v == 0) return "0";
        uint256 tmp = v;
        uint256 len;
        while (tmp != 0) { len++; tmp /= 10; }
        bytes memory buf = new bytes(len);
        while (v != 0) { len--; buf[len] = bytes1(uint8(48 + v % 10)); v /= 10; }
        return string(buf);
    }
}
